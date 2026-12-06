"""Source registry: built-in API sources plus every keiyoushi extension whose
theme tachi implements (see gen_sources.py)."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from ..config import data_dir
from .apithemes import Iken, MangaK
from .asura import AsuraScans
from .base import Source
from .custom_en import CUSTOM_EN
from .madara import Madara
from .mangadex import MangaDex
from .mangathemesia import MangaThemesia
from .webtoons import Webtoons

THEMES = {"madara": Madara, "mangathemesia": MangaThemesia, "iken": Iken, "mangak": MangaK}
BUNDLED = Path(__file__).resolve().parent.parent / "data" / "sources.json"
MANGADEX_LANGS = ["en", "es", "es-la", "pt-br", "fr", "id", "it", "ru", "tr", "vi", "ja", "ko", "zh"]


def registry_path() -> Path:
    """A user-updated list (`tachi update-sources`) wins over the bundled one."""
    user = data_dir() / "sources.json"
    return user if user.exists() else BUNDLED


def all_sources() -> dict[str, Source]:
    """Every source, built once per version of the source list: when the weekly check (or
    `tachi update-sources`) writes a new list, a running server picks it up on its next request."""
    path = registry_path()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0.0
    return _build(str(path), mtime)


@lru_cache(maxsize=1)
def _build(path: str, mtime: float) -> dict[str, Source]:
    out: dict[str, Source] = {}
    for cls in [AsuraScans, *CUSTOM_EN, Webtoons]:  # hand-written English sources
        src = cls()
        out[src.id] = src
    for lang in MANGADEX_LANGS:
        sid = "mangadex" if lang == "en" else f"mangadex-{lang}"
        out[sid] = MangaDex({"id": sid, "name": f"MangaDex ({lang})", "lang": lang})
    for meta in json.loads(Path(path).read_text()):
        cls = THEMES.get(meta["theme"])
        if cls and meta["id"] not in out:
            out[meta["id"]] = cls(meta)
    return out


def get(source_id: str) -> Source:
    sources = all_sources()
    if source_id in sources:
        return sources[source_id]
    key = source_id.lower().replace(" ", "")
    for s in sources.values():
        if s.name.lower().replace(" ", "") == key:
            return s
    raise KeyError(source_id)


def find(query: str) -> list[Source]:
    q = query.lower()
    return [s for s in all_sources().values() if q in s.id or q in s.name.lower() or q in s.base_url]


def for_url(url: str) -> Source | None:
    return next((s for s in all_sources().values() if s.owns_url(url)), None)
