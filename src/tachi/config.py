"""Config and reading history, stored as JSON under ~/.config/tachi and ~/.local/share/tachi."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

DEFAULT_CONFIG = {
    # sources searched when no --source is given (all English translations)
    "default_sources": ["asurascans", "flamecomics", "weebcentral", "mangadex", "toonily",
                        "mangapill", "mangakatana", "tcbscans", "manhuaplus"],
    "lang": "en",
    "show_nsfw": True,
    "reader_port": 0,  # 0 = pick a free port
    "auto_backup_hours": 24,  # 0 disables automatic backups
    "auto_backup_keep": 7,
    "auto_update_hours": 6,  # tachi serve checks the library for new chapters this often (0 = off)
    "auto_check_days": 7,  # manhwa refreshes the source list and tests sources this often (0 = off)
}


def config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "tachi"


def data_dir() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "tachi"


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path: Path, data, private: bool = False) -> None:
    """Atomic write. private=True makes the file owner-only (used for tracker tokens)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    if private:
        tmp.chmod(0o600)
    tmp.replace(path)


_read, _write = read_json, write_json


def load_config() -> dict:
    return {**DEFAULT_CONFIG, **_read(config_dir() / "config.json", {})}


def save_config(cfg: dict) -> None:
    _write(config_dir() / "config.json", cfg)


# ------------------------------------------------------------------ history
def _history_path() -> Path:
    return data_dir() / "history.json"


def load_history() -> list[dict]:
    return _read(_history_path(), [])


_history_lock = threading.Lock()


def entry_done(h: dict | None) -> bool:
    """Has the current chapter of this history entry been finished? Older entries (e.g.
    imported from Tachimanga) don't say, and a read mark there can also mean "opened", so
    they count as not finished: resuming on the last page beats skipping a chapter."""
    return bool(h and h.get("done"))


def record_read(source_id: str, manga_url: str, title: str, chapter_url: str, chapter_name: str,
                pos: float = 0.0, cover: str | None = None, finished: bool = False,
                pages: int | None = None, next_chapter: dict | None = None) -> dict:
    """Most recent title first. Keeps the reading position inside the chapter
    (page index + fraction of that page), so every device can resume at the same spot.
    A chapter only counts as read once you reach its end (finished=True): opening one
    to peek doesn't mark it."""
    with _history_lock:
        hist = load_history()
        prev = next((h for h in hist if h["manga_url"] == manga_url), {})
        read = prev.get("read", [])
        if finished:
            read = [u for u in read if u != chapter_url] + [chapter_url]
        same = prev.get("chapter_url") == chapter_url
        done = finished or (same and entry_done(prev))  # stays finished if you scroll back up
        entry = {
            "source": source_id, "manga_url": manga_url, "title": title or prev.get("title", ""),
            "cover": cover or prev.get("cover"),
            "chapter_url": chapter_url, "chapter": chapter_name,
            "pos": round(max(0.0, float(pos)), 3),
            "pages": pages or (prev.get("pages") if same else None),
            "done": done,
            "next": next_chapter if done else None,
            "read": read[-3000:], "at": int(time.time()),
        }
        if done and not next_chapter and same:
            entry["next"] = prev.get("next")
        _write(_history_path(), [entry] + [h for h in hist if h["manga_url"] != manga_url][:199])
        return entry


def mark_read(source_id: str, manga_url: str, title: str, cover: str | None, urls: list[str], read: bool,
              current: dict | None = None) -> dict:
    """Mark chapters read or unread by hand (e.g. "this and everything before")."""
    with _history_lock:
        hist = load_history()
        prev = next((h for h in hist if h["manga_url"] == manga_url), None)
        have = (prev or {}).get("read", [])
        if read:
            new = set(urls)
            have = [u for u in have if u not in new] + list(urls)
        else:
            drop = set(urls)
            have = [u for u in have if u not in drop]
        if prev:
            entry = {**prev, "read": have[-3000:]}
            if not read and prev.get("chapter_url") in set(urls):
                entry["done"], entry["next"] = False, None
        else:
            if not read or not current:
                return {}
            entry = {"source": source_id, "manga_url": manga_url, "title": title, "cover": cover,
                     "chapter_url": current["url"], "chapter": current["name"], "pos": 0.0, "pages": None,
                     "done": True, "next": current.get("next"), "read": have[-3000:], "at": int(time.time())}
        rest = [h for h in hist if h["manga_url"] != manga_url]
        _write(_history_path(), ([entry] + rest) if not prev else [entry if h is prev else h for h in hist])
        return entry


def remove_history(manga_url: str) -> None:
    with _history_lock:
        _write(_history_path(), [h for h in load_history() if h["manga_url"] != manga_url])
