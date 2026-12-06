from __future__ import annotations

import re
from abc import ABC, abstractmethod
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from ..models import Chapter, Manga, Page

_JSOUP_PSEUDO = [
    (re.compile(r":containsOwn\("), ":-soup-contains-own("),
    (re.compile(r":contains\("), ":-soup-contains("),
]


def css(selector: str) -> str:
    """Translate jsoup-only pseudo selectors to soupsieve equivalents."""
    for pat, repl in _JSOUP_PSEUDO:
        selector = pat.sub(repl, selector)
    # jsoup accepts unquoted :contains(Status); soupsieve wants quotes
    return re.sub(r"(:-soup-contains(?:-own)?\()([^\"')][^)]*)\)", r'\1"\2")', selector)


def select(node, selector: str) -> list[Tag]:
    try:
        return node.select(css(selector))
    except Exception:
        # a selector soupsieve can't parse: try each comma part on its own
        out: list[Tag] = []
        for part in selector.split(","):
            try:
                out.extend(node.select(css(part.strip())))
            except Exception:
                pass
        return out


def select_one(node, selector: str) -> Tag | None:
    """Like jsoup's selectFirst: the node itself counts as a match (BeautifulSoup only
    searches descendants), e.g. a chapter row that is itself the <a>."""
    if isinstance(node, Tag) and node.parent is not None:
        try:
            if node.css.match(css(selector)):
                return node
        except Exception:  # noqa: BLE001 - unparseable selector: fall back to descendants
            pass
    found = select(node, selector)
    return found[0] if found else None


def text(node: Tag | None) -> str:
    return " ".join(node.get_text(" ").split()) if node else ""


def own_text(node: Tag | None) -> str:
    if node is None:
        return ""
    return " ".join("".join(s for s in node.find_all(string=True, recursive=False)).split())


def absurl(base: str, url: str | None) -> str:
    return urljoin(base, url.strip()) if url else ""


def img_url(doc_url: str, img: Tag | None) -> str:
    if img is None:
        return ""
    for attr in ("data-src", "data-lazy-src", "data-lzl-src", "data-cfsrc", "data-manga-src", "data-original"):
        if img.get(attr):
            return absurl(doc_url, img[attr])
    if img.get("srcset"):
        best = img["srcset"].split(",")[-1].strip().split(" ")[0]
        return absurl(doc_url, best)
    return absurl(doc_url, img.get("src"))


_NUM = re.compile(r"(?:ch(?:apter|\.)?|ep(?:isode)?|cap[ií]tulo|b[öo]l[üu]m|#)?\s*(\d+(?:\.\d+)?)", re.I)


def chapter_number(name: str) -> float | None:
    m = _NUM.search(name)
    return float(m.group(1)) if m else None


class Source(ABC):
    """Common interface every source implements."""

    id: str
    name: str
    lang: str
    base_url: str
    nsfw: bool = False

    def __init__(self, meta: dict):
        self.meta = meta
        self.id = meta["id"]
        self.name = meta["name"]
        self.lang = meta.get("lang", "en")
        self.base_url = meta.get("baseUrl", "").rstrip("/")
        self.nsfw = meta.get("nsfw", False)
        self.theme = meta.get("theme", "")

    @property
    def headers(self) -> dict:
        return {"Referer": self.base_url + "/"}

    @abstractmethod
    def search(self, query: str, page: int = 1) -> list[Manga]: ...

    @abstractmethod
    def popular(self, page: int = 1) -> list[Manga]: ...

    # Catalogue browsing: (key, label) sort orders the site supports, first = default.
    SORTS: list[tuple[str, str]] = [("popular", "Popular")]
    SINGLE_PAGE = False  # the whole catalogue comes in one page (page 2+ would repeat it)

    def sorts(self) -> list[tuple[str, str]]:
        return self.SORTS

    def browse(self, sort: str = "", page: int = 1, filters: dict | None = None) -> list[Manga]:
        """One page of the site's catalogue in the given order (a key from sorts()), optionally narrowed
        by filters ({key: value} with keys from filters())."""
        if self.SINGLE_PAGE and page > 1:
            return []
        keys = [k for k, _ in self.sorts()]
        sort = sort if sort in keys else keys[0]
        allowed = {f["key"]: {o["value"] for o in f["options"]} for f in self.filters()} if filters else {}
        filters = {k: v for k, v in (filters or {}).items() if v and v in allowed.get(k, ())}
        return self._browse_filtered(sort, page, filters) if filters else self._browse(sort, page)

    def _browse(self, sort: str, page: int) -> list[Manga]:
        return self.popular(page)

    def filters(self) -> list[dict]:
        """Catalogue filters the site supports: [{key, label, options: [{value, label}]}] (see details.py)."""
        return []

    def _browse_filtered(self, sort: str, page: int, filters: dict) -> list[Manga]:
        return self._browse(sort, page)

    def details(self, manga: Manga) -> dict:
        """Summary, genres, status, author and type. chapters() fills them in when it already read the
        series page; otherwise the page is fetched here."""
        if manga.extra.get("details"):
            return manga.extra["details"]
        from .. import http
        from .details import html_details
        manga.extra["details"] = html_details(http.get_soup(manga.url, headers=self.headers))
        return manga.extra["details"]

    @abstractmethod
    def chapters(self, manga: Manga) -> list[Chapter]:
        """Chapters newest-first, as sites list them."""

    @abstractmethod
    def pages(self, chapter: Chapter) -> list[Page]: ...

    API_IMAGE_HOSTS: tuple[str, ...] = ()  # image hosts that want the plain API client, not a browser

    def api_images(self, url: str) -> bool:
        from urllib.parse import urlparse
        return urlparse(url).netloc in self.API_IMAGE_HOSTS

    def process_image(self, page: Page, body: bytes, ctype: str) -> tuple[bytes, str]:
        """Hook for sources that serve scrambled images. Default: unchanged."""
        return body, ctype

    def owns_url(self, url: str) -> bool:
        from urllib.parse import urlparse
        host = urlparse(url).netloc.removeprefix("www.")
        return bool(self.base_url) and host == urlparse(self.base_url).netloc.removeprefix("www.")

    def manga_from_url(self, url: str) -> Manga:
        return Manga(self.id, url, url.rstrip("/").rsplit("/", 1)[-1].replace("-", " ").title())

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.id} {self.base_url}>"

