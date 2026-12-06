from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Manga:
    source_id: str
    url: str  # absolute URL (or API id for API sources)
    title: str
    cover: str | None = None
    extra: dict = field(default_factory=dict)


@dataclass
class Chapter:
    url: str
    name: str
    date: str | None = None
    number: float | None = None
    extra: dict = field(default_factory=dict)


@dataclass
class Page:
    index: int
    image_url: str
    referer: str | None = None
    extra: dict = field(default_factory=dict)  # e.g. tile layout for scrambled images
