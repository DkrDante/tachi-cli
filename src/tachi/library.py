"""Library: titles you follow, with new-chapter detection and per-title tracker links."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from .config import data_dir, read_json, write_json
from .models import Chapter, Manga


def _path():
    return data_dir() / "library.json"


_lock = threading.RLock()  # the web app writes from several threads


def load() -> list[dict]:
    return read_json(_path(), [])


def save(entries: list[dict]) -> None:
    with _lock:
        write_json(_path(), entries)


def _locked(fn):
    def wrapper(*a, **kw):
        with _lock:
            return fn(*a, **kw)
    wrapper.__name__, wrapper.__doc__ = fn.__name__, fn.__doc__
    return wrapper


def find(manga_url: str) -> dict | None:
    return next((e for e in load() if e["url"] == manga_url), None)


@_locked
def add(manga: Manga, chapters: list[Chapter] | None = None) -> dict:
    entries = load()
    existing = next((e for e in entries if e["url"] == manga.url), None)
    if existing:
        return existing
    entry = {
        "source": manga.source_id, "url": manga.url, "title": manga.title, "cover": manga.cover,
        "added": int(time.time()), "known_chapters": [c.url for c in chapters or []],
        "unread_new": 0, "last_checked": int(time.time()) if chapters is not None else 0, "tracking": {},
    }
    entries.insert(0, entry)
    save(entries)
    return entry


@_locked
def remove(manga_url: str) -> bool:
    entries = load()
    kept = [e for e in entries if e["url"] != manga_url]
    save(kept)
    return len(kept) != len(entries)


@_locked
def update_entry(manga_url: str, **fields) -> None:
    entries = load()
    for e in entries:
        if e["url"] == manga_url:
            e.update(fields)
    save(entries)


def mark_seen(manga_url: str) -> None:
    """Opening a title clears its 'new chapters' badge."""
    update_entry(manga_url, unread_new=0)


@dataclass
class UpdateResult:
    entry: dict
    new: list[Chapter]
    error: str | None = None


def _feed_path():
    return data_dir() / "updates.json"


def load_feed() -> list[dict]:
    """New chapters found by update checks, newest first (the Updates tab)."""
    return read_json(_feed_path(), [])


def last_check() -> int:
    return read_json(data_dir() / "updates_meta.json", {}).get("last_check", 0)


def _record_feed(results: list["UpdateResult"], stamp: bool = True) -> None:
    now = int(time.time())
    items = []
    for r in results:
        for c in r.new:
            items.append({"source": r.entry["source"], "manga_url": r.entry["url"], "title": r.entry["title"],
                          "cover": r.entry.get("cover"), "chapter_url": c.url, "chapter": c.name,
                          "number": c.number, "found": now})
    with _lock:
        if items:
            seen = {i["chapter_url"] for i in items}
            write_json(_feed_path(), (items + [f for f in load_feed() if f["chapter_url"] not in seen])[:500])
        if stamp:  # a full update check (not one title's page)
            write_json(data_dir() / "updates_meta.json", {"last_check": now})


_check_lock = threading.Lock()  # one update check at a time (manual + background)


def check_updates(entries: list[dict] | None = None, workers: int = 8, on_result=None) -> list[UpdateResult]:
    """Fetch chapter lists for library titles and report chapters not seen before."""
    with _check_lock:
        return _check_updates(entries, workers, on_result)


def _check_updates(entries, workers, on_result) -> list[UpdateResult]:
    from . import sources

    entries = entries if entries is not None else load()
    original_url = {id(e): e["url"] for e in entries}  # check() may rewrite entry["url"]
    results: list[UpdateResult] = []

    def check(entry: dict) -> UpdateResult:
        src = sources.get(entry["source"])
        manga = Manga(entry["source"], entry["url"], entry["title"], entry.get("cover"))
        chapters = src.chapters(manga)
        known = set(entry.get("known_chapters") or [])
        new = [c for c in chapters if c.url not in known] if known else []
        entry["known_chapters"] = [c.url for c in chapters]
        entry["unread_new"] = entry.get("unread_new", 0) + len(new)
        entry["last_checked"] = int(time.time())
        entry["url"] = manga.url  # sources may follow redirects (e.g. Asura's rotating slugs)
        return UpdateResult(entry, new)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(check, e): e for e in entries}
        for fut in as_completed(futs):
            try:
                res = fut.result()
            except Exception as ex:
                res = UpdateResult(futs[fut], [], str(ex)[:120])
            results.append(res)
            if on_result:
                on_result(res)

    # merge only the fields this check owns, so edits made meanwhile (e.g. tracker links) survive
    checked = {original_url[id(r.entry)]: r.entry for r in results if r.error is None}
    with _lock:
        current = load()
        for i, e in enumerate(current):
            upd = checked.get(e["url"])
            if upd is not None:
                current[i] = {**e, **{k: upd[k] for k in ("known_chapters", "unread_new", "last_checked", "url")}}
        save(current)
    _record_feed(results)
    return results


def sync_chapters(manga_url: str, chapters: list[Chapter]) -> int:
    """A title's page fetched its chapter list: store it as the library's known list, so the library and the
    title page agree on chapters left. Chapters not seen before go to the Updates feed, as an update check
    would. Returns how many were new."""
    urls = [c.url for c in chapters]
    if not urls:
        return 0
    with _lock:
        entries = load()
        e = next((x for x in entries if x["url"] == manga_url), None)
        if e is None or e.get("known_chapters") == urls:
            return 0
        known = set(e.get("known_chapters") or [])
        new = [c for c in chapters if c.url not in known] if known else []
        e["known_chapters"] = urls
        e["unread_new"] = e.get("unread_new", 0) + len(new)
        save(entries)
    if new:
        _record_feed([UpdateResult(e, new)], stamp=False)
    return len(new)


def refresh_covers(workers: int = 8, on_result=None) -> int:
    """Re-read each library/history title's cover from its source (covers move when sites change domain)."""
    from . import sources
    from .config import _history_lock, _history_path, load_history

    targets: dict[str, tuple[str, str]] = {}
    for e in load():
        targets[e["url"]] = (e["source"], e["title"])
    for h in load_history():
        targets.setdefault(h["manga_url"], (h["source"], h["title"]))

    def fetch(item):
        url, (sid, title) = item
        manga = Manga(sid, url, title, None)
        try:
            sources.get(sid).chapters(manga)
        except Exception:  # noqa: BLE001 - keep the old cover
            manga.cover = None
        if on_result:
            on_result(title, manga.cover)
        return url, manga.cover

    with ThreadPoolExecutor(max_workers=workers) as pool:
        found = {u: c for u, c in pool.map(fetch, targets.items()) if c}
    with _lock:
        entries = load()
        for e in entries:
            e["cover"] = found.get(e["url"], e.get("cover"))
        save(entries)
    with _history_lock:
        hist = load_history()
        for h in hist:
            h["cover"] = found.get(h["manga_url"], h.get("cover"))
        write_json(_history_path(), hist)
    return len(found)

