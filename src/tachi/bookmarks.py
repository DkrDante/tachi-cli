"""Page bookmarks: a spot in a chapter you want to come back to (a panel, a scene, a quote)."""

from __future__ import annotations

import hashlib
import threading
import time

from .config import data_dir, read_json, write_json

_lock = threading.Lock()


def _path():
    return data_dir() / "bookmarks.json"


def load() -> list[dict]:
    """Newest first."""
    return read_json(_path(), [])


def bookmark_id(chapter_url: str, page: int) -> str:
    return hashlib.sha1(f"{chapter_url}\n{page}".encode()).hexdigest()[:12]


def add(source_id: str, manga_url: str, title: str, cover: str | None, chapter_url: str, chapter: str,
        page: int, pos: float | None = None, note: str = "") -> dict:
    bid = bookmark_id(chapter_url, page)
    entry = {"id": bid, "source": source_id, "manga_url": manga_url, "title": title, "cover": cover,
             "chapter_url": chapter_url, "chapter": chapter, "page": int(page),
             "pos": float(pos if pos is not None else page), "note": note[:300], "at": int(time.time())}
    with _lock:
        write_json(_path(), [entry] + [b for b in load() if b["id"] != bid][:999])
    return entry


def remove(bid: str) -> bool:
    with _lock:
        items = load()
        kept = [b for b in items if b["id"] != bid]
        write_json(_path(), kept)
    return len(kept) != len(items)
