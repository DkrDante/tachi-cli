"""Import a Tachimanga backup (.tmb) into tachi's library and history.

A .tmb is a zip holding contents.zip, which holds tachimanga.db (SQLite). We read
library titles, reading history and read chapters from it. Each title is matched to
a tachi source by name; if tachi doesn't support that source (or it's down), the
title is migrated: searched on the default sources and matched by title. Read
chapters are matched by chapter number against the live chapter list, so they line
up with tachi's own chapter URLs.

The import writes tachi's normal data files, so it only needs to run once.
"""

from __future__ import annotations

import io
import re
import sqlite3
import tempfile
import time
import unicodedata
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import library, sources
from .config import _history_lock, _history_path, load_config, load_history, write_json
from .models import Chapter, Manga
from .sources.base import chapter_number

# Tachimanga source names whose tachi id differs from the plain name match.
ALIASES = {"manhua plus": "manhuaplus", "flame comics": "flamecomics", "asura scans": "asurascans"}


@dataclass
class Item:
    title: str
    source_name: str
    url: str                     # as stored in the backup (may be relative)
    cover: str | None
    in_library: bool
    read_numbers: set[float] = field(default_factory=set)
    last_number: float | None = None
    last_name: str | None = None
    last_page: int = 0
    last_read_at: int = 0        # seconds
    # filled in by resolve()
    manga: Manga | None = None
    chapters: list[Chapter] = field(default_factory=list)
    status: str = ""             # "ok" | "migrated" | "missing"
    note: str = ""


def _open_db(path: Path, tmp: Path) -> Path:
    with zipfile.ZipFile(path) as outer:
        names = outer.namelist()
        if "contents.zip" in names:
            inner = zipfile.ZipFile(io.BytesIO(outer.read("contents.zip")))
        else:
            inner = outer
        db = next((n for n in inner.namelist() if n.endswith("tachimanga.db")), None)
        if not db:
            raise ValueError("No tachimanga.db inside this file. Is it a Tachimanga backup (.tmb)?")
        out = tmp / "tachimanga.db"
        out.write_bytes(inner.read(db))
        return out


def _secs(t) -> int:
    t = int(t or 0)
    return t // 1000 if t > 10**11 else t  # some columns are in ms


def _number(num, name: str | None) -> float | None:
    """Tachimanga stores -1 when it couldn't parse a number (e.g. "Episode 12"): parse the name."""
    if num is not None and float(num) >= 0:
        return round(float(num), 2)
    n = chapter_number(name or "")
    return round(n, 2) if n is not None else None


def read_backup(path: Path) -> list[Item]:
    with tempfile.TemporaryDirectory() as td:
        db = sqlite3.connect(_open_db(Path(path), Path(td)))
        db.row_factory = sqlite3.Row
        q = db.execute
        rows = q("""
            SELECT m.id, m.title, m.url, m.thumbnail_url, m.in_library, COALESCE(s.name, '') AS src,
                   h.last_chapter_id, h.last_read_at
            FROM Manga m LEFT JOIN Source s ON s.id = m.source
            LEFT JOIN History h ON h.manga_id = m.id AND h.is_delete = 0
            WHERE m.in_library = 1 OR h.id IS NOT NULL
               OR EXISTS (SELECT 1 FROM Chapter c WHERE c.manga = m.id AND c.read = 1)""").fetchall()
        items = []
        for r in rows:
            it = Item(r["title"], r["src"], r["url"], r["thumbnail_url"], bool(r["in_library"]),
                      last_read_at=_secs(r["last_read_at"]))
            newest = None  # newest read chapter: the "last read" when there's no History row
            for c in q("SELECT name, chapter_number, last_read_at FROM Chapter WHERE manga = ? AND read = 1",
                       (r["id"],)):
                n = _number(c["chapter_number"], c["name"])
                if n is not None:
                    it.read_numbers.add(n)
                if newest is None or _secs(c["last_read_at"]) > newest[2]:
                    newest = (c["name"], n, _secs(c["last_read_at"]))
            if r["last_chapter_id"]:
                c = q("SELECT name, chapter_number, last_page_read FROM Chapter WHERE id = ?",
                      (r["last_chapter_id"],)).fetchone()
                if c:
                    it.last_name, it.last_page = c["name"], int(c["last_page_read"] or 0)
                    it.last_number = _number(c["chapter_number"], c["name"])
            if it.last_name is None and newest:
                it.last_name, it.last_number, it.last_read_at = newest[0], newest[1], it.last_read_at or newest[2]
            items.append(it)
        db.close()
    return _merge_same_title(items)


def _merge_same_title(items: list[Item]) -> list[Item]:
    """The same series is often in the backup once per source you read it on. Keep one entry
    (library first, then most recently read), carrying every read chapter and the latest position."""
    groups: dict[str, list[Item]] = {}
    for it in items:
        groups.setdefault(_norm(it.title) or it.url, []).append(it)
    out = []
    for group in groups.values():
        group.sort(key=lambda i: (i.in_library, _tachi_source(i.source_name) is not None, i.last_read_at), reverse=True)
        keep = group[0]
        if not _tachi_source(keep.source_name):  # same title on a source tachi can read directly: use that one
            alt = next((i for i in group if _tachi_source(i.source_name)), None)
            if alt:
                keep.source_name, keep.url, keep.cover = alt.source_name, alt.url, keep.cover or alt.cover
        latest = max(group, key=lambda i: i.last_read_at)
        for other in group[1:]:
            keep.read_numbers |= other.read_numbers
            keep.in_library |= other.in_library
        keep.last_name, keep.last_number, keep.last_page = latest.last_name, latest.last_number, latest.last_page
        keep.last_read_at = latest.last_read_at
        out.append(keep)
    out.sort(key=lambda i: i.last_read_at, reverse=True)
    return out


def _norm(title: str) -> str:
    t = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"\[.*?\]|\(.*?\)", "", t)
    return re.sub(r"[^a-z0-9]+", "", t)


def _tachi_source(name: str):
    key = ALIASES.get(name.lower(), name)
    try:
        return sources.get(key)
    except KeyError:
        return None


def _abs(src, url: str) -> str:
    if url.startswith("http"):
        return url
    if src.id == "asurascans":  # Tachimanga stores /series/<slug>; tachi resolves /comics/<slug>
        return f"{src.base_url}/comics/{url.rstrip('/').rsplit('/', 1)[-1]}"
    return src.base_url + "/" + url.lstrip("/")


def _try_direct(it: Item) -> bool:
    src = _tachi_source(it.source_name)
    if not src:
        it.note = f"{it.source_name or 'unknown source'} isn't in tachi"
        return False
    try:
        url = _abs(src, it.url)
        # no cover yet: the source fills in its current one (the backup's often points at an old domain)
        manga = src.manga_from_url(url) if src.id == "asurascans" else Manga(src.id, url, it.title, None)
        manga.title, manga.cover = it.title, None
        chapters = src.chapters(manga)
        manga.cover = manga.cover or it.cover
    except Exception as e:  # noqa: BLE001 - any site failure means "try migrating"
        it.note = f"{src.name} failed ({str(e)[:60]})"
        return False
    if not chapters:
        it.note = f"{src.name} returned no chapters"
        return False
    it.manga, it.chapters, it.status = manga, chapters, "ok"
    return True


def _try_migrate(it: Item, search_ids: list[str]) -> bool:
    want = _norm(it.title)
    for sid in search_ids:
        try:
            src = sources.get(sid)
            hit = next((m for m in src.search(it.title)[:10] if _norm(m.title) == want), None)
            if not hit:
                continue
            chapters = src.chapters(hit)
        except Exception:  # noqa: BLE001
            continue
        if chapters:
            it.manga, it.chapters, it.status = hit, chapters, "migrated"
            own = _tachi_source(it.source_name)
            if own and own.id == src.id:
                it.status, it.note = "ok", ""  # found again on its own source
            else:
                it.note = f"{it.note}; moved to {src.name}" if it.note else f"moved to {src.name}"
            return True
    it.status = "missing"
    it.note = (it.note + "; " if it.note else "") + "not found on other sources"
    return False


def resolve(items: list[Item], workers: int = 8, on_item=None) -> None:
    search_ids = [s for s in load_config()["default_sources"] if s in sources.all_sources()]

    def work(it: Item):
        if not _try_direct(it):
            own = _tachi_source(it.source_name)  # same site first: the title's link may just have changed
            _try_migrate(it, ([own.id] if own else []) + [s for s in search_ids if not own or s != own.id])
        if on_item:
            on_item(it)

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(work, items))


def _match(chapters: list[Chapter], number: float | None, name: str | None) -> Chapter | None:
    if number is not None:
        for c in chapters:
            if c.number is not None and round(c.number, 2) == number:
                return c
    if name:
        return next((c for c in chapters if c.name.strip().lower() == name.strip().lower()), None)
    return None


def _merge_resolved(items: list[Item]) -> list[Item]:
    """After matching, two backup entries can turn out to be the same series under different names
    ("Omniscient Reader" on one site, "...'s Viewpoint" on another). Keep one per series."""
    groups: dict[str, list[Item]] = {}
    rest = []
    for it in items:
        if it.manga:
            groups.setdefault(_norm(it.manga.title) or it.manga.url, []).append(it)
        else:
            rest.append(it)
    out = []
    for group in groups.values():
        group.sort(key=lambda i: (i.in_library, i.last_read_at), reverse=True)
        keep, latest = group[0], max(group, key=lambda i: i.last_read_at)
        for other in group[1:]:
            keep.read_numbers |= other.read_numbers
            keep.in_library |= other.in_library
        if latest is not keep:
            keep.last_name, keep.last_number, keep.last_page = latest.last_name, latest.last_number, latest.last_page
            keep.last_read_at = latest.last_read_at
        out.append(keep)
    return out + rest


def apply(items: list[Item]) -> dict:
    """Merge resolved items into the library and history. Existing tachi data wins on conflicts
    except that read chapters are unioned and the newer 'last read' is kept."""
    now = int(time.time())
    items = _merge_resolved(items)
    added = 0
    with library._lock:
        lib = library.load()
        have = {e["url"] for e in lib}
        for it in items:
            if not (it.in_library and it.manga) or it.manga.url in have:
                continue
            lib.append({
                "source": it.manga.source_id, "url": it.manga.url, "title": it.manga.title,
                "cover": it.manga.cover or it.cover, "added": now,
                "known_chapters": [c.url for c in it.chapters], "unread_new": 0,
                "last_checked": now, "tracking": {},
            })
            have.add(it.manga.url)
            added += 1
        library.save(lib)

    hist_added = 0
    with _history_lock:
        hist = {h["manga_url"]: h for h in load_history()}
        for it in items:
            if not it.manga:
                continue
            read = [c.url for c in it.chapters if c.number is not None and round(c.number, 2) in it.read_numbers]
            last = _match(it.chapters, it.last_number, it.last_name)
            if not last and read:
                last = next(c for c in it.chapters if c.url in read)  # chapters are newest first
            if not last:
                continue
            prev = hist.get(it.manga.url)
            entry = {
                "source": it.manga.source_id, "manga_url": it.manga.url, "title": it.manga.title,
                "cover": it.manga.cover or it.cover, "chapter_url": last.url, "chapter": last.name,
                "pos": float(it.last_page), "read": read[-3000:], "at": it.last_read_at or now,
            }
            if prev:
                merged_read = list(dict.fromkeys(prev.get("read", []) + read))[-3000:]
                if prev.get("at", 0) >= entry["at"]:
                    entry = {**prev, "read": merged_read}
                else:
                    entry["read"] = merged_read
            else:
                hist_added += 1
            hist[it.manga.url] = entry
        ordered = sorted(hist.values(), key=lambda h: h.get("at", 0), reverse=True)[:200]
        write_json(_history_path(), ordered)
    return {"library_added": added, "history_added": hist_added}
