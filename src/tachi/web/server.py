"""`tachi serve`: the whole app (library, search, reader) as a web app for your
phone. It shares library, history and tracker logins with the CLI, so the two stay in sync.

Security model: it's a personal server. Every API/image request must carry the
access key (a random token in ~/.config/tachi/web.json). A device gets it either from
the link printed by `tachi serve`, or by typing the password set with `tachi password`
(the key is then stored on the device, so the password is asked once per device).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import secrets
import socket
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import BaseHTTPRequestHandler

from ..serverutil import QuietThreadingHTTPServer, QuietTLSServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .. import bookmarks, http, library, sources, trackers
from ..config import (config_dir, entry_done, load_config, load_history, mark_read, read_json, record_read, remove_history,
                      write_json)
from ..models import Chapter, Manga, Page
from ..sources.base import Source

STATIC = Path(__file__).parent / "static"
CHAPTER_TTL = 600
IMAGE_CACHE_MB = 600  # pages and covers kept on disk; the oldest go first past this


# ----------------------------------------------------------------- access key
def access_key(reset: bool = False) -> str:
    path = config_dir() / "web.json"
    data = read_json(path, {})
    if reset or not data.get("key"):
        data["key"] = secrets.token_urlsafe(18)
        write_json(path, data, private=True)
    return data["key"]


# ------------------------------------------------------------------- password
def _pw_hash(password: str, salt: bytes, rounds: int) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds).hex()


def set_password(password: str | None) -> None:
    """Set (or with None, remove) the password that lets a device sign in without the link."""
    path = config_dir() / "web.json"
    data = read_json(path, {})
    if password:
        salt, rounds = secrets.token_bytes(16), 240_000
        data["password"] = {"salt": salt.hex(), "rounds": rounds, "hash": _pw_hash(password, salt, rounds)}
    else:
        data.pop("password", None)
    write_json(path, data, private=True)


def has_password() -> bool:
    return bool(read_json(config_dir() / "web.json", {}).get("password"))


def check_password(password: str) -> bool:
    pw = read_json(config_dir() / "web.json", {}).get("password")
    if not pw or not password:
        return False
    return hmac.compare_digest(_pw_hash(password, bytes.fromhex(pw["salt"]), pw["rounds"]), pw["hash"])


class _LoginLimiter:
    """At most 8 wrong passwords per address per 10 minutes, so it can't be guessed by brute force."""
    def __init__(self, tries: int = 8, window: float = 600):
        self.tries, self.window, self.fails, self.lock = tries, window, {}, threading.Lock()

    def blocked(self, ip: str) -> bool:
        with self.lock:
            now = time.time()
            self.fails[ip] = [t for t in self.fails.get(ip, []) if now - t < self.window]
            return len(self.fails[ip]) >= self.tries

    def failed(self, ip: str) -> None:
        with self.lock:
            self.fails.setdefault(ip, []).append(time.time())


def stable_hostname() -> str | None:
    """The computer's Bonjour name (e.g. Yashs-MacBook-Pro.local). Unlike the Wi-Fi address, it doesn't
    change when the router hands out a new one, so links and Home Screen icons keep working."""
    import platform
    import subprocess
    if platform.system() == "Darwin":
        try:
            name = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True,
                                  timeout=3).stdout.strip()
            if name:
                return name + ".local"
        except (OSError, subprocess.SubprocessError):
            pass
    host = socket.gethostname()
    if not host or host == "localhost":
        return None
    return host if host.endswith(".local") else host.split(".")[0] + ".local"


def lan_addresses() -> list[str]:
    """Ways a phone can reach this computer, best first: the stable .local name, then the current IP."""
    out = []
    name = stable_hostname()
    if name:
        out.append(name)
    try:  # the interface used for outbound traffic (no packet is actually sent)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            out.append(s.getsockname()[0])
    except OSError:
        pass
    return out


# ---------------------------------------------------------------------- state
class App:
    https_port: int | None = None

    def __init__(self):
        self._lock = threading.Lock()
        self._chapters: dict[tuple[str, str], tuple[float, Manga, list[Chapter]]] = {}
        self._pages: dict[str, tuple[Source, list[Page]]] = {}
        self._cache = tempfile.TemporaryDirectory(prefix="tachi-web-")
        self._pool = ThreadPoolExecutor(max_workers=16)
        self._cache_bytes = 0
        self._trim_lock = threading.Lock()

    # chapters -----------------------------------------------------------
    def manga_and_chapters(self, src: Source, url: str, fresh: bool = False) -> tuple[Manga, list[Chapter]]:
        key = (src.id, url)
        with self._lock:
            hit = self._chapters.get(key)
        if hit and not fresh and time.time() - hit[0] < CHAPTER_TTL:
            return hit[1], hit[2]
        lib_entry = library.find(url)
        hist = next((h for h in load_history() if h["manga_url"] == url), None)
        title = (lib_entry or {}).get("title") or (hist or {}).get("title")
        cover = (lib_entry or {}).get("cover") or (hist or {}).get("cover")
        manga = Manga(src.id, url, title, cover) if title else src.manga_from_url(url)
        chapters = src.chapters(manga)
        with self._lock:
            self._chapters[key] = (time.time(), manga, chapters)
            if manga.url != url:
                self._chapters[(src.id, manga.url)] = (time.time(), manga, chapters)
        return manga, chapters

    # pages / images -----------------------------------------------------------
    def page_key(self, src: Source, chapter_url: str) -> str:
        return hashlib.sha1(f"{src.id}\n{chapter_url}".encode()).hexdigest()[:20]

    def pages(self, src: Source, chapter: Chapter) -> tuple[str, list[Page]]:
        key = self.page_key(src, chapter.url)
        with self._lock:
            if key in self._pages:
                return key, self._pages[key][1]
        pages = src.pages(chapter)
        with self._lock:
            self._pages[key] = (src, pages)
        return key, pages

    def prefetch_chapter(self, src: Source, chapter: Chapter, first_n: int = 4) -> None:
        def run():
            try:
                key, pages = self.pages(src, chapter)
                for i in range(min(first_n, len(pages))):
                    self.image(key, i)
            except Exception:
                pass
        self._pool.submit(run)

    def _fetch_cached(self, cache_id: str, url: str, referer: str, transform=None, api: bool = False) -> tuple[bytes, str]:
        path = Path(self._cache.name) / hashlib.sha1(cache_id.encode()).hexdigest()
        meta = path.with_suffix(".type")
        if path.exists() and meta.exists():
            try:
                body = path.read_bytes()
                path.touch()  # recently used: trimmed last
                return body, meta.read_text()
            except OSError:  # trimmed meanwhile: fetch again
                pass
        r = http.get(url, headers={"Referer": referer, "Accept": "image/avif,image/webp,image/*,*/*;q=0.8"}, api=api)
        ctype = r.headers.get("content-type", "")
        if ctype.startswith(("text/", "application/json")):
            # a bot check or error page instead of the picture: don't cache it, let the app show a placeholder
            raise http.HttpError(f"GET {url}: got {ctype.split(';')[0]}, not an image")
        if not ctype.startswith("image/"):
            ctype = mimetypes.guess_type(url.split("?")[0])[0] or "image/jpeg"
        body = r.content
        if transform:
            body, ctype = transform(body, ctype)
        path.write_bytes(body)
        meta.write_text(ctype)
        self._cache_bytes += len(body)
        if self._cache_bytes > IMAGE_CACHE_MB * 1024 * 1024:
            self._pool.submit(self._trim_cache)
        return body, ctype

    def _trim_cache(self) -> None:
        """Delete the least recently used images until the cache is back to 75% of its limit."""
        if not self._trim_lock.acquire(blocking=False):
            return
        try:
            files = []
            for f in Path(self._cache.name).iterdir():
                if f.suffix != ".type":
                    try:
                        st = f.stat()
                        files.append((st.st_mtime, st.st_size, f))
                    except OSError:
                        pass
            total = sum(sz for _, sz, _ in files)
            goal = IMAGE_CACHE_MB * 1024 * 1024 * 0.75
            for _, sz, f in sorted(files):
                if total <= goal:
                    break
                f.unlink(missing_ok=True)
                f.with_suffix(".type").unlink(missing_ok=True)
                total -= sz
            self._cache_bytes = int(total)
        finally:
            self._trim_lock.release()

    def image(self, key: str, i: int) -> tuple[bytes, str]:
        with self._lock:
            src, pages = self._pages[key]
        page = pages[i]
        return self._fetch_cached(f"page\n{page.image_url}", page.image_url, page.referer or src.base_url + "/",
                                  lambda b, c: src.process_image(page, b, c), api=src.api_images(page.image_url))

    def cover(self, src: Source, url: str) -> tuple[bytes, str]:
        return self._fetch_cached(f"cover\n{url}", url, src.base_url + "/", api=src.api_images(url))

    def close(self):
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._cache.cleanup()


def _manga_json(m: Manga) -> dict:
    src = sources.get(m.source_id)
    return {"source": m.source_id, "sourceName": src.name, "url": m.url, "title": " ".join((m.title or "").split()),
            "cover": m.cover}


def search(srcs: list[Source], fn, limit: int = 12, timeout: float = 25) -> dict:
    results, failed = [], []
    with ThreadPoolExecutor(max_workers=min(16, len(srcs) or 1)) as pool:
        futs = {pool.submit(fn, s): s for s in srcs}
        try:
            for fut in as_completed(futs, timeout=timeout):
                s = futs[fut]
                try:
                    results.extend(_manga_json(m) for m in fut.result()[:limit])
                except Exception as e:
                    failed.append({"source": s.name, "error": str(e)[:120]})
        except TimeoutError:
            failed += [{"source": s.name, "error": "timed out"} for f, s in futs.items() if not f.done()]
    order = {s.id: i for i, s in enumerate(srcs)}
    results.sort(key=lambda r: order.get(r["source"], 0))
    return {"results": results, "failed": failed}


# -------------------------------------------------------------------- handler
def make_handler(app: App, key: str):
    key_b = key.encode()
    limiter = _LoginLimiter()
    cookie = f"tachi_key={key}; Path=/; Max-Age=31536000; SameSite=Lax; HttpOnly"

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):  # noqa: A002
            pass

        # helpers ------------------------------------------------------------
        def _send(self, code: int, body: bytes, ctype: str, headers: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _json(self, data, code: int = 200):
            self._send(code, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8",
                       {"Cache-Control": "no-store"})

        def _authed(self, query: dict) -> bool:
            cands = [self.headers.get("X-Tachi-Key", ""), query.get("key", [""])[0]]
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == "tachi_key":
                    cands.append(v)
            return any(c and hmac.compare_digest(c.encode(), key_b) for c in cands)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}") if n else {}

        def _source(self, sid: str) -> Source:
            try:
                return sources.get(sid)
            except KeyError:
                raise ValueError(f"unknown source {sid}")

        def _static(self, name: str, ctype: str, cache: bool = False):
            self._send(200, (STATIC / name).read_bytes(), ctype,
                       {"Cache-Control": "max-age=3600" if cache else "no-cache"})

        # routing ------------------------------------------------------------
        def do_GET(self):
            url = urlparse(self.path)
            q = parse_qs(url.query)
            path = url.path
            if path in ("/", "/index.html"):
                headers = {"Cache-Control": "no-cache"}
                if self._authed(q):  # cookie lets <img> requests through
                    headers["Set-Cookie"] = cookie
                self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8", headers)
                return
            if path == "/manifest.webmanifest":
                return self._static("manifest.webmanifest", "application/manifest+json", True)
            if path == "/icon.svg":
                return self._static("icon.svg", "image/svg+xml", True)
            if path == "/apple-touch-icon.png":
                return self._static("apple-touch-icon.png", "image/png", True)
            if path == "/sw.js":
                return self._send(200, (STATIC / "sw.js").read_bytes(), "text/javascript; charset=utf-8",
                                  {"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})
            if path == "/ca.crt":  # the public half of tachi's local certificate authority (see tls.py)
                from .tls import ca_cert_path
                if not ca_cert_path().exists():
                    return self._json({"error": "HTTPS isn't set up"}, 404)
                return self._send(200, ca_cert_path().read_bytes(), "application/x-x509-ca-cert",
                                  {"Content-Disposition": 'attachment; filename="tachi-ca.crt"'})
            if not self._authed(q):
                return self._json({"error": "unauthorized", "password": has_password()}, 401)
            try:
                self.route_get(path, q)
            except (http.HttpError, trackers.TrackerError) as e:
                self._json({"error": str(e)}, 502)
            except (KeyError, IndexError, ValueError) as e:
                self._json({"error": f"bad request: {e}"}, 400)
            except Exception as e:
                self._json({"error": f"{type(e).__name__}: {e}"}, 500)

        def do_POST(self):
            url = urlparse(self.path)
            q = parse_qs(url.query)
            if url.path == "/api/login":  # the one write that needs no key: it's how a device gets the key
                return self._login()
            # header-only auth for writes (cookies alone would allow cross-site POSTs)
            if not hmac.compare_digest(self.headers.get("X-Tachi-Key", "").encode(), key_b):
                return self._json({"error": "unauthorized"}, 401)
            try:
                self.route_post(url.path, self._body(), q)
            except (http.HttpError, trackers.TrackerError) as e:
                self._json({"error": str(e)}, 502)
            except (KeyError, IndexError, ValueError) as e:
                self._json({"error": f"bad request: {e}"}, 400)
            except Exception as e:
                self._json({"error": f"{type(e).__name__}: {e}"}, 500)

        def _login(self):
            ip = self.client_address[0]
            if not has_password():
                return self._json({"error": "No password is set. On the computer run: tachi password"}, 403)
            if limiter.blocked(ip):
                return self._json({"error": "Too many wrong passwords. Try again in 10 minutes."}, 429)
            try:
                password = str(self._body().get("password") or "")
            except ValueError:
                password = ""
            if not check_password(password):
                limiter.failed(ip)
                time.sleep(0.6)
                return self._json({"error": "Wrong password"}, 401)
            self._send(200, json.dumps({"key": key}).encode(), "application/json",
                       {"Cache-Control": "no-store", "Set-Cookie": cookie})

        def route_get(self, path: str, q: dict):
            one = lambda k, d=None: q.get(k, [d])[0]  # noqa: E731
            if path == "/api/home":
                cfg = load_config()
                # every title's last position, without the (long) read-chapter lists
                full = load_history()
                by_url = {h["manga_url"]: h for h in full}
                lib = []
                for e in library.load():
                    known = e.get("known_chapters") or []
                    lib.append({**{k: v for k, v in e.items() if k != "known_chapters"},
                                "total": len(known), "left": _chapters_left(known, by_url.get(e["url"]))})
                left = {e["url"]: e["left"] for e in lib}
                hist = [{**{k: v for k, v in h.items() if k != "read"}, "left": left.get(h["manga_url"]),
                         "done": entry_done(h), "readCount": len(h.get("read") or [])} for h in full]
                return self._json({
                    "library": lib, "history": hist, "httpsPort": app.https_port,
                    "defaultSources": cfg["default_sources"],
                    "trackers": {k: t.logged_in for k, t in trackers.TRACKERS.items()},
                    "lastCheck": library.last_check(), "unreadUpdates": _unread_updates(),
                })
            if path == "/api/bookmarks":
                return self._json({"items": bookmarks.load()})
            if path == "/api/feed":
                read = _read_set()
                return self._json({
                    "items": [{**f, "read": f["chapter_url"] in read} for f in library.load_feed()[:300]],
                    "lastCheck": library.last_check(), "checking": library._check_lock.locked(),
                })
            if path == "/api/sources":
                lang = one("lang", load_config()["lang"])
                return self._json([{"id": s.id, "name": s.name, "lang": s.lang, "nsfw": s.nsfw, "theme": s.theme}
                                   for s in sources.all_sources().values() if s.lang in (lang, "all")])
            if path == "/api/search":
                ids = [i for i in (one("src") or "").split(",") if i] or load_config()["default_sources"]
                srcs = [s for i in ids if (s := sources.all_sources().get(i))]
                query = (one("q") or "").strip()
                if not query:
                    raise ValueError("empty query")
                return self._json(search(srcs, lambda s: s.search(query)))
            if path == "/api/popular":
                src = self._source(one("src"))
                return self._json(search([src], lambda s: s.popular(int(one("page", "1"))), limit=60))
            if path == "/api/browse":  # one site's catalogue, sorted, page by page (or searched)
                src = self._source(one("src"))
                page, query = max(1, int(one("page", "1"))), (one("q") or "").strip()
                sorts = src.sorts()
                sort = one("sort") if one("sort") in [k for k, _ in sorts] else sorts[0][0]
                chosen = {k[2:]: v[0] for k, v in q.items() if k.startswith("f_") and v and v[0]}
                items = src.search(query, page) if query else src.browse(sort, page, chosen)
                try:
                    filters = src.filters() if page == 1 and not query else None
                except Exception:  # noqa: BLE001 - filters are optional
                    filters = []
                return self._json({
                    "source": {"id": src.id, "name": src.name, "url": src.base_url},
                    "sorts": [{"key": k, "label": label} for k, label in sorts], "sort": sort, "page": page,
                    "filters": filters, "results": [_manga_json(m) for m in items],
                })
            if path == "/api/details":
                src = self._source(one("src"))
                manga, _ = app.manga_and_chapters(src, one("url"))
                return self._json(src.details(manga))
            if path == "/api/manga":
                src = self._source(one("src"))
                manga, chapters = app.manga_and_chapters(src, one("url"), fresh=one("fresh") == "1")
                urls = (manga.url, one("url"))
                hist = next((h for h in load_history() if h["manga_url"] in urls), None)
                read = set((hist or {}).get("read", []))
                entry = library.find(manga.url)
                if entry is not None:  # the library's counts follow the list you're looking at
                    library.sync_chapters(entry["url"], chapters)
                return self._json({
                    "manga": _manga_json(manga), "inLibrary": entry is not None,
                    "details": manga.extra.get("details"),
                    "tracking": sorted((entry or {}).get("tracking", {})),
                    "history": {**{k: v for k, v in hist.items() if k != "read"}, "done": entry_done(hist)} if hist else None,
                    "bookmarks": [b for b in bookmarks.load() if b["manga_url"] in urls],
                    "chapters": [{"url": c.url, "name": c.name, "date": c.date, "number": c.number, "read": c.url in read} for c in chapters],
                })
            if path == "/api/chapter":
                src = self._source(one("src"))
                manga, chapters = app.manga_and_chapters(src, one("manga"))
                idx = next(i for i, c in enumerate(chapters) if c.url == one("url"))
                key, pages = app.pages(src, chapters[idx])
                # chapters are newest-first: "next" to read is the one before in the list
                nxt = chapters[idx - 1] if idx > 0 else None
                prv = chapters[idx + 1] if idx + 1 < len(chapters) else None
                # where to pick up: the saved spot if this is the chapter you were on and you hadn't finished it
                hist = next((h for h in load_history() if h["manga_url"] in (manga.url, one("manga"))), None)
                same = bool(hist) and hist.get("chapter_url") == chapters[idx].url
                pos = float(hist.get("pos") or 0) if same else 0.0
                finished = same and (entry_done(hist) or (bool(pages) and pos >= len(pages) - 0.5))
                if finished and nxt and one("resume") == "1":  # "Continue" on a finished chapter: go to the next one
                    return self._json({"redirect": nxt.url})
                if nxt:
                    app.prefetch_chapter(src, nxt)
                return self._json({
                    "resume": pos if 0.05 < pos and not finished else None,
                    "name": chapters[idx].name, "url": chapters[idx].url, "mangaTitle": manga.title,
                    "pages": [f"/img/{key}/{p.index}" for p in pages],
                    "next": {"url": nxt.url, "name": nxt.name} if nxt else None,
                    "prev": {"url": prv.url, "name": prv.name} if prv else None,
                })
            if path.startswith("/img/"):
                _, _, key, i = path.split("/")
                body, ctype = app.image(key, int(i))
                return self._send(200, body, ctype, {"Cache-Control": "private, max-age=86400"})
            if path == "/cover":
                src = self._source(one("src"))
                body, ctype = app.cover(src, one("u"))
                return self._send(200, body, ctype, {"Cache-Control": "private, max-age=604800"})
            self._json({"error": "not found"}, 404)

        def route_post(self, path: str, body: dict, q: dict):
            if path == "/api/logout":  # forget this device's cookie (the page can't: it's HttpOnly)
                return self._send(200, b'{"ok": true}', "application/json",
                                  {"Set-Cookie": "tachi_key=; Path=/; Max-Age=0; SameSite=Lax; HttpOnly"})
            if path == "/api/progress":
                src = self._source(body["src"])
                finished = bool(body.get("finished"))
                nxt, num = None, None
                if finished:  # remember what comes next, for "Up next" on every device
                    chs = app.manga_and_chapters(src, body["manga"])[1]
                    i = next((i for i, c in enumerate(chs) if c.url == body["chapter"]), None)
                    if i is not None:
                        num = chs[i].number
                        if i > 0:
                            nxt = {"url": chs[i - 1].url, "name": chs[i - 1].name}
                entry = record_read(src.id, body["manga"], body.get("title") or "", body["chapter"],
                                    body.get("chapterName") or "", pos=body.get("pos", 0), cover=body.get("cover"),
                                    finished=finished, pages=body.get("pages"), next_chapter=nxt)
                lib_entry = library.find(body["manga"])
                if body.get("opened") and lib_entry:
                    library.mark_seen(body["manga"])
                if finished and body.get("newlyFinished") and lib_entry and lib_entry.get("tracking"):
                    trackers.sync_in_background(lib_entry["tracking"], num, report=lambda m: print("  •", m))
                return self._json({"ok": True, "at": entry["at"]})
            if path == "/api/mark":
                src = self._source(body["src"])
                manga, chapters = app.manga_and_chapters(src, body["manga"])
                urls, current = list(body.get("urls") or []), None
                if body.get("upTo"):  # this chapter and every older one
                    i = next(i for i, c in enumerate(chapters) if c.url == body["upTo"])
                    urls = [c.url for c in chapters[i:]]
                    current = {"url": chapters[i].url, "name": chapters[i].name,
                               "next": {"url": chapters[i - 1].url, "name": chapters[i - 1].name} if i > 0 else None}
                elif urls:
                    c = next((c for c in chapters if c.url == urls[0]), None)
                    current = {"url": c.url, "name": c.name, "next": None} if c else None
                mark_read(src.id, manga.url, body.get("title") or manga.title, body.get("cover") or manga.cover,
                          urls, bool(body.get("read", True)), current)
                return self._json({"ok": True, "count": len(urls)})
            if path == "/api/history/remove":
                remove_history(body["manga"])
                return self._json({"ok": True})
            if path == "/api/bookmark":
                if body.get("action") == "remove":
                    bookmarks.remove(body["id"])
                else:
                    b = bookmarks.add(body["src"], body["manga"], body.get("title") or "", body.get("cover"),
                                      body["chapter"], body.get("chapterName") or "", int(body["page"]),
                                      body.get("pos"), body.get("note") or "")
                    return self._json({"ok": True, "bookmark": b})
                return self._json({"ok": True})
            if path == "/api/library":
                url = body["url"]
                if body.get("action") == "remove":
                    library.remove(url)
                    return self._json({"inLibrary": False})
                src = self._source(body["src"])
                manga, chapters = app.manga_and_chapters(src, url)
                library.add(manga, chapters)
                return self._json({"inLibrary": True})
            if path == "/api/updates":
                results = library.check_updates()
                return self._json({
                    "updated": [{"title": r.entry["title"], "url": r.entry["url"], "source": r.entry["source"],
                                 "new": [c.name for c in r.new]} for r in results if r.new],
                    "failed": [{"title": r.entry["title"], "error": r.error} for r in results if r.error],
                })
            self._json({"error": "not found"}, 404)

    return Handler


def _chapters_left(known: list[str], h: dict | None) -> int | None:
    """Chapters newer than the furthest one you've read (the current one counts until you finish it).
    `known` is newest first."""
    if not known:
        return None
    read = set((h or {}).get("read", []))
    furthest = next((i for i, u in enumerate(known) if u in read), None)
    cur = known.index(h["chapter_url"]) if h and h.get("chapter_url") in known else None
    if cur is not None and (furthest is None or cur < furthest):
        return cur + (0 if entry_done(h) else 1)
    return furthest if furthest is not None else len(known)


def _read_set() -> set[str]:
    return {u for h in load_history() for u in h.get("read", [])}


def _unread_updates() -> int:
    read = _read_set()
    return sum(1 for f in library.load_feed()[:300] if f["chapter_url"] not in read)


def _auto_updates(stop: threading.Event) -> None:
    """Check the library for new chapters every `auto_update_hours` while the server runs."""
    while not stop.wait(30):
        hours = float(load_config().get("auto_update_hours") or 0)
        if hours <= 0 or not library.load() or time.time() - library.last_check() < hours * 3600:
            continue
        try:
            results = library.check_updates()
            n = sum(len(r.new) for r in results)
            print(f"  • update check: {n} new chapter(s)" if n else "  • update check: nothing new", flush=True)
        except Exception as e:  # noqa: BLE001 - never kill the server over a failed check
            print(f"  • update check failed: {e}", flush=True)


def serve(host: str = "0.0.0.0", port: int = 8765, on_ready=None) -> None:
    key = access_key()
    app = App()
    stop = threading.Event()
    threading.Thread(target=_auto_updates, args=(stop,), daemon=True, name="auto-updates").start()
    handler = make_handler(app, key)
    server = QuietThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    tls_server = _start_https(app, handler, host, server.server_port + 1)
    if on_ready:
        on_ready(server.server_port, key)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()
        if tls_server:
            tls_server.shutdown()
            tls_server.server_close()
        app.close()


def _start_https(app: App, handler, host: str, port: int):
    """The same app over HTTPS on the next port, for offline reading on phones (see tls.py)."""
    try:
        from .tls import context

        srv = QuietTLSServer((host, port), handler, context([h for h in lan_addresses()]))
    except Exception as e:  # noqa: BLE001 - https is optional; plain http keeps working
        print(f"  • https not available ({e}); offline reading on the phone needs it", flush=True)
        return None
    app.https_port = srv.server_port
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True, name="https").start()
    return srv
