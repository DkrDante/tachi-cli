"""Local web reader: a tiny HTTP server that serves a vertical-scroll reader and
proxies page images (sites need the right Referer and TLS fingerprint)."""

from __future__ import annotations

import hashlib
import json
import mimetypes
import tempfile
import threading
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler

from ..serverutil import QuietThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .. import http, library, trackers
from ..config import record_read
from ..models import Chapter, Manga, Page
from ..sources.base import Source

STATIC = Path(__file__).parent / "static"


class ReaderSession:
    def __init__(self, source: Source, manga: Manga, chapters: list[Chapter], notify=None):
        self.source = source
        self.manga = manga
        self.notify = notify or (lambda msg: None)
        self._synced: set[str] = set()
        # sites list newest-first; the reader goes oldest -> newest
        self.source_order = chapters
        self.chapters = list(reversed(chapters))
        self._pages: dict[int, list[Page]] = {}
        self._lock = threading.Lock()
        self._cache = tempfile.TemporaryDirectory(prefix="tachi-")
        self._pool = ThreadPoolExecutor(max_workers=6)

    def index_of(self, chapter: Chapter) -> int:
        return next(i for i, c in enumerate(self.chapters) if c.url == chapter.url)

    def pages(self, i: int) -> list[Page]:
        with self._lock:
            if i in self._pages:
                return self._pages[i]
        pages = self.source.pages(self.chapters[i])
        with self._lock:
            self._pages[i] = pages
        return pages

    def prefetch(self, i: int, first_n: int = 4) -> None:
        """Warm the next chapter so turning the page is instant."""
        if not 0 <= i < len(self.chapters):
            return

        def run():
            try:
                for p in range(min(first_n, len(self.pages(i)))):
                    self.image(i, p)
            except Exception:
                pass
        self._pool.submit(run)

    def image(self, i: int, p: int) -> tuple[bytes, str]:
        page = self.pages(i)[p]
        key = hashlib.sha1(page.image_url.encode()).hexdigest()
        path = Path(self._cache.name) / key
        meta = path.with_suffix(".type")
        if path.exists() and meta.exists():
            return path.read_bytes(), meta.read_text()
        headers = {"Referer": page.referer or self.source.base_url + "/",
                   "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"}
        r = http.get(page.image_url, headers=headers, api=self.source.api_images(page.image_url))
        ctype = r.headers.get("content-type", "")
        if ctype.startswith(("text/", "application/json")):  # a bot check instead of the picture: don't cache it
            raise http.HttpError(f"GET {page.image_url}: got {ctype.split(';')[0]}, not an image")
        if not ctype.startswith("image/"):  # some CDNs send application/octet-stream
            ctype = mimetypes.guess_type(page.image_url.split("?")[0])[0] or "image/jpeg"
        body, ctype = self.source.process_image(page, r.content, ctype)
        path.write_bytes(body)
        meta.write_text(ctype)
        return body, ctype

    def chapter_payload(self, i: int) -> dict:
        ch = self.chapters[i]
        pages = self.pages(i)
        record_read(self.source.id, self.manga.url, self.manga.title, ch.url, ch.name, finished=True)
        entry = library.find(self.manga.url)
        if entry:
            library.mark_seen(self.manga.url)
            if entry.get("tracking") and ch.url not in self._synced:
                self._synced.add(ch.url)
                trackers.sync_in_background(entry["tracking"], ch.number, report=self.notify)
        self.prefetch(i + 1)
        return {
            "index": i, "name": ch.name, "url": ch.url,
            "pages": [f"/img/{i}/{p.index}" for p in pages],
            "prev": i - 1 if i > 0 else None,
            "next": i + 1 if i + 1 < len(self.chapters) else None,
        }

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._cache.cleanup()


def make_handler(session: ReaderSession):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002 - keep the terminal quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str, cache: bool = False):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _json(self, data, code=200):
            self._send(code, json.dumps(data).encode(), "application/json")

        def do_GET(self):
            url = urlparse(self.path)
            parts = [p for p in url.path.split("/") if p]
            try:
                if not parts:
                    self._send(200, (STATIC / "reader.html").read_bytes(), "text/html; charset=utf-8")
                elif parts == ["api", "state"]:
                    start = parse_qs(url.query).get("start", [None])[0]
                    self._json({
                        "title": session.manga.title, "source": session.source.name,
                        "mangaUrl": session.manga.url, "cover": session.manga.cover,
                        "chapters": [c.name for c in session.chapters],
                        "start": int(start) if start else None,
                        "inLibrary": library.find(session.manga.url) is not None,
                        "tracking": sorted((library.find(session.manga.url) or {}).get("tracking", {})),
                    })
                elif len(parts) == 3 and parts[:2] == ["api", "chapter"]:
                    self._json(session.chapter_payload(int(parts[2])))
                elif len(parts) == 3 and parts[0] == "img":
                    body, ctype = session.image(int(parts[1]), int(parts[2]))
                    self._send(200, body, ctype, cache=True)
                else:
                    self._send(404, b"not found", "text/plain")
            except (http.HttpError, IndexError, ValueError) as e:
                self._json({"error": str(e)}, 502)
            except Exception as e:  # never kill the server thread
                self._json({"error": f"{type(e).__name__}: {e}"}, 500)

        def do_POST(self):
            # only the reader page itself may change state (blocks cross-site POSTs)
            if self.headers.get("X-Tachi") != "1":
                self._send(403, b"forbidden", "text/plain")
                return
            if urlparse(self.path).path == "/api/library":
                if library.find(session.manga.url):
                    library.remove(session.manga.url)
                    self._json({"inLibrary": False})
                else:
                    library.add(session.manga, session.source_order)
                    session.notify(f"Added {session.manga.title} to your library")
                    self._json({"inLibrary": True})
            else:
                self._send(404, b"not found", "text/plain")

    return Handler


def serve(source: Source, manga: Manga, chapters: list[Chapter], start: Chapter,
          port: int = 0, open_browser: bool = True, on_ready=None, notify=None) -> None:
    session = ReaderSession(source, manga, chapters, notify=notify)
    server = QuietThreadingHTTPServer(("127.0.0.1", port), make_handler(session))
    server.daemon_threads = True
    url = f"http://127.0.0.1:{server.server_port}/?start={session.index_of(start)}"
    session.prefetch(session.index_of(start))
    if on_ready:
        on_ready(url)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        session.close()
