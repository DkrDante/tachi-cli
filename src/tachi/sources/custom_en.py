"""Hand-written English sources, ported from keiyoushi extensions that use
custom code instead of a shared theme."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from urllib.parse import quote_plus

from .. import http
from ..models import Chapter, Manga, Page
from .details import html_details
from .base import Source, absurl, chapter_number, own_text, text


class _Custom(Source):
    ID = NAME = BASE = ""
    NSFW = False

    def __init__(self, meta: dict | None = None):
        super().__init__({"id": self.ID, "name": self.NAME, "lang": "en", "baseUrl": self.BASE,
                          "theme": "custom", "nsfw": self.NSFW, **(meta or {})})


# --------------------------------------------------------------- Flame Comics
class FlameComics(_Custom):
    """Next.js site: data comes from /_next/data/<buildId>/... JSON routes."""
    ID, NAME, BASE = "flamecomics", "Flame Comics", "https://flamecomics.xyz"
    CDN = "https://cdn.flamecomics.xyz/uploads/images/series"
    _build_id: str | None = None

    def _data(self, path: str, params: dict | None = None, retry: bool = True) -> dict:
        if not self._build_id:
            doc = http.get_soup(self.BASE, headers=self.headers)
            nd = doc.select_one("script#__NEXT_DATA__")
            if nd is None:
                raise http.HttpError("Flame Comics: buildId not found")
            type(self)._build_id = json.loads(nd.get_text())["buildId"]
        r = http.get(f"{self.BASE}/_next/data/{self._build_id}/{path}", params=params, headers=self.headers, ok404=True)
        if r.status_code == 404 and retry:  # new deploy -> new buildId
            type(self)._build_id = None
            return self._data(path, params, retry=False)
        if r.status_code == 404:
            raise http.HttpError(f"Flame Comics: {path} not found")
        return r.json()["pageProps"]

    def _to_manga(self, s: dict) -> Manga | None:
        sid = s.get("series_id")
        if sid is None:
            return None
        return Manga(self.id, f"{self.BASE}/series/{sid}", s["title"],
                     f"{self.CDN}/{sid}/{s['cover']}?{s.get('last_edit', '')}", {"sid": sid})

    def _series(self) -> list[dict]:
        return self._data("browse.json")["series"]

    def search(self, query: str, page: int = 1) -> list[Manga]:
        norm = lambda t: re.sub(r"[^a-z0-9 ]", "", t.lower())  # noqa: E731
        q = norm(query)
        return [m for s in self._series() if q in norm(s["title"]) if (m := self._to_manga(s))] if page == 1 else []

    def popular(self, page: int = 1) -> list[Manga]:
        series = sorted(self._series(), key=lambda s: s.get("popularityRank") or 1 << 30)
        return [m for s in series if (m := self._to_manga(s))]

    SORTS = [("popular", "Popular"), ("update", "Latest updates"), ("likes", "Most liked"), ("title", "A–Z")]
    SINGLE_PAGE = True

    def _browse(self, sort: str, page: int) -> list[Manga]:
        def num(v):
            try:
                return float(v)
            except (TypeError, ValueError):
                return 0.0
        series = self._series()
        if sort == "update":
            series = sorted(series, key=lambda s: num(s.get("last_edit")), reverse=True)
        elif sort == "likes":
            series = sorted(series, key=lambda s: num(s.get("likes")), reverse=True)
        elif sort == "title":
            series = sorted(series, key=lambda s: s["title"].lower())
        else:
            return self.popular()
        return [m for s in series if (m := self._to_manga(s))]

    def filters(self) -> list[dict]:
        from .details import GENRE, STATUS, TYPE, filter_def, opt
        series = self._series()
        vals = lambda f: sorted({str(v) for s in series for v in (s.get(f) if isinstance(s.get(f), list) else [s.get(f)]) if v})  # noqa: E731
        return [filter_def(GENRE, "Genre", [opt(g, g) for g in vals("categories")]),
                filter_def(STATUS, "Status", [opt(v, v) for v in vals("status")]),
                filter_def(TYPE, "Type", [opt(v, v) for v in vals("type")])]

    def _browse_filtered(self, sort: str, page: int, filters: dict) -> list[Manga]:
        ok = {f"{self.BASE}/series/{s['series_id']}" for s in self._series() if s.get("series_id") is not None
              and (not filters.get("genre") or filters["genre"] in (s.get("categories") or []))
              and (not filters.get("status") or s.get("status") == filters["status"])
              and (not filters.get("type") or s.get("type") == filters["type"])}
        return [m for m in self._browse(sort, page) if m.url in ok]

    def chapters(self, manga: Manga) -> list[Chapter]:
        sid = str(manga.extra.get("sid") or manga.url.rstrip("/").rsplit("/", 1)[-1])
        props = self._data(f"series/{sid}.json", {"id": sid})
        manga.title = props["series"]["title"]
        from .details import make
        se = props["series"]
        cats = se.get("categories") or se.get("tags")
        if isinstance(cats, str):
            try:
                cats = json.loads(cats)
            except ValueError:
                cats = [c.strip() for c in cats.split(",")]
        manga.extra["details"] = make(se.get("description"), cats or [], se.get("status"),
                                      [se.get("author"), se.get("artist")], se.get("type"))
        out = []
        for c in props["chapters"]:
            n = f"{float(c['chapter']):g}"  # API sends "315.00"
            name = f"Chapter {n}" + (f" - {c['title']}" if c.get("title") else "")
            date = datetime.fromtimestamp(c["release_date"], timezone.utc).strftime("%Y-%m-%d") if c.get("release_date") else None
            out.append(Chapter(f"{self.BASE}/series/{sid}/{c['token']}", name, date, float(c["chapter"]),
                               {"sid": sid, "token": c["token"]}))
        return out

    def pages(self, chapter: Chapter) -> list[Page]:
        sid, token = chapter.url.rstrip("/").split("/")[-2:]
        ch = self._data(f"series/{sid}/{token}.json", {"id": sid, "token": token})["chapter"]
        return [Page(i, f"{self.CDN}/{sid}/{token}/{img['name']}?{ch.get('release_date', '')}", self.BASE + "/")
                for i, img in enumerate(ch["images"].values())]

    def manga_from_url(self, url: str) -> Manga:
        sid = url.split("/series/", 1)[1].split("/", 1)[0]
        return Manga(self.id, f"{self.BASE}/series/{sid}", f"Series {sid}", None, {"sid": sid})


# --------------------------------------------------------------- Weeb Central
class WeebCentral(_Custom):
    """Large library of manga/manhwa (official + scanlated English)."""
    ID, NAME, BASE = "weebcentral", "Weeb Central", "https://weebcentral.com"

    def _img(self, el) -> str | None:
        src = el.select_one("source")
        if src and src.get("srcset"):
            return src["srcset"].replace("small", "normal")
        img = el.select_one("img")
        return absurl(self.BASE, img.get("src")) if img else None

    SORTS = [("Popularity", "Popular"), ("Subscribers", "Most followed"), ("Latest Updates", "Latest updates"),
             ("Recently Added", "Newest"), ("Alphabet", "A–Z")]

    def _browse(self, sort: str, page: int) -> list[Manga]:
        return self._search("", page, sort)

    def filters(self) -> list[dict]:
        from .details import STATUS, TYPE, filter_def, opt
        return [filter_def(STATUS, "Status", [opt(v, v.replace("Complete", "Completed")) for v in ("Ongoing", "Complete", "Hiatus", "Canceled")]),
                filter_def(TYPE, "Type", [opt(v, v) for v in ("Manhwa", "Manhua", "Manga", "OEL")])]

    def _browse_filtered(self, sort: str, page: int, filters: dict) -> list[Manga]:
        return self._search("", page, sort, filters)

    def details(self, manga: Manga) -> dict:
        if manga.extra.get("details"):
            return manga.extra["details"]
        from .details import _labelled, make
        doc = http.get_soup(manga.url, headers=self.headers)
        tags = _labelled(doc, "tags?") or ""
        desc = doc.select_one("p.whitespace-pre-wrap")
        manga.extra["details"] = make(desc.decode_contents() if desc else None, [t for t in re.split(r"\s*,\s*", tags) if t],
                                      _labelled(doc, "status"), _labelled(doc, "authors?"), _labelled(doc, "type"))
        return manga.extra["details"]

    def _search(self, query: str, page: int, sort: str, filters: dict | None = None) -> list[Manga]:
        q = re.sub(r"[!#:(),-]", " ", query).strip()
        params = {"text": q, "sort": sort, "order": "Ascending" if sort == "Alphabet" else "Descending", "official": "Any", "anime": "Any", "adult": "Any",
                  "display_mode": "Full Display", "limit": "32", "offset": str((page - 1) * 32)}
        if filters and filters.get("status"):
            params["included_status"] = filters["status"]
        if filters and filters.get("type"):
            params["included_type"] = filters["type"]
        doc = http.get_soup(f"{self.BASE}/search/data", params=params, headers=self.headers)
        out = []
        for a in doc.select("article > section > a"):
            title_el = a.select_one("div:not([class]):last-child")
            out.append(Manga(self.id, absurl(self.BASE, a["href"]), text(title_el) or text(a), self._img(a)))
        return out

    def search(self, query: str, page: int = 1) -> list[Manga]:
        return self._search(query, page, "Best Match")

    def popular(self, page: int = 1) -> list[Manga]:
        return self._search("", page, "Popularity")

    def chapters(self, manga: Manga) -> list[Chapter]:
        sid = manga.url.split("/series/", 1)[1].split("/", 1)[0]
        doc = http.get_soup(f"{self.BASE}/series/{sid}/full-chapter-list", headers=self.headers)
        out = []
        for a in doc.select("div[x-data] > a"):
            name = text(a.select_one("span.flex > span")) or text(a)
            t = a.select_one("time[datetime]")
            out.append(Chapter(absurl(self.BASE, a["href"]), name, t["datetime"][:10] if t else None, chapter_number(name)))
        return out

    def pages(self, chapter: Chapter) -> list[Page]:
        doc = http.get_soup(f"{chapter.url.rstrip('/')}/images", headers=self.headers,
                            params={"is_prev": "False", "reading_style": "long_strip"})
        return [Page(i, absurl(self.BASE, img["src"]), self.BASE + "/")
                for i, img in enumerate(doc.select("section[x-data*=scroll] > img"))]  # jsoup's ~= is a regex match


# ------------------------------------------------------------------ MangaPill
class MangaPill(_Custom):
    ID, NAME, BASE = "mangapill", "MangaPill", "https://mangapill.com"

    def _cards(self, doc, selector: str = ".grid > div:not([class])") -> list[Manga]:
        out = []
        for el in doc.select(selector):
            a = el.select_one("a[href^='/manga/']")
            if not a:
                continue
            img = el.select_one("img")
            out.append(Manga(self.id, absurl(self.BASE, a["href"]), text(el.select_one("div.line-clamp-2")) or text(a),
                             img.get("data-src") if img else None))
        return out

    def search(self, query: str, page: int = 1) -> list[Manga]:
        return self._cards(http.get_soup(f"{self.BASE}/search?q={quote_plus(query)}&page={page}", headers=self.headers))

    SORTS = [("trending", "Trending")]
    SINGLE_PAGE = True

    def popular(self, page: int = 1) -> list[Manga]:
        doc = http.get_soup(self.BASE + "/", headers=self.headers)
        return self._cards(doc, "div:has(h4:-soup-contains('Trending')) > .grid > div:not([class])")

    def chapters(self, manga: Manga) -> list[Chapter]:
        doc = http.get_soup(manga.url, headers=self.headers)
        manga.extra["details"] = html_details(doc)
        return [Chapter(absurl(self.BASE, a["href"]), text(a), None, chapter_number(text(a)))
                for a in doc.select("#chapters > div > a")]

    def pages(self, chapter: Chapter) -> list[Page]:
        doc = http.get_soup(chapter.url, headers=self.headers)
        return [Page(i, img.get("data-src") or img.get("src"), self.BASE + "/")
                for i, img in enumerate(doc.select("picture img"))]


# ------------------------------------------------------------------ TCB Scans
class TCBScans(_Custom):
    """One Piece, Jujutsu Kaisen, etc. Small catalogue, so search filters the project list."""
    ID, NAME, BASE = "tcbscans", "TCB Scans", "https://tcbonepiecechapters.com"

    def popular(self, page: int = 1) -> list[Manga]:
        doc = http.get_soup(f"{self.BASE}/projects", headers=self.headers)
        out = []
        for el in doc.select("div.bg-card"):
            a = el.select_one("a[href].text-white")
            if a:
                img = el.select_one("img")
                out.append(Manga(self.id, absurl(self.BASE, a["href"]), text(a), absurl(self.BASE, img.get("src")) if img else None))
        return out

    SORTS = [("all", "All titles")]
    SINGLE_PAGE = True

    def search(self, query: str, page: int = 1) -> list[Manga]:
        q = query.lower()
        return [m for m in self.popular() if q in m.title.lower()] if page == 1 else []

    def chapters(self, manga: Manga) -> list[Chapter]:
        doc = http.get_soup(manga.url, headers=self.headers)
        manga.extra["details"] = html_details(doc)
        out = []
        for a in doc.select("div.grid a"):
            title = text(a.select_one("div.font-bold:not(.flex)"))
            desc = text(a.select_one(".text-gray-500"))
            m = re.search(r"\d+.?\d+$", title)
            name = (f"Chapter {m.group()}" if m else title) + (f": {desc}" if desc else "")
            out.append(Chapter(absurl(self.BASE, a["href"]), name, None, chapter_number(name)))
        return out

    def pages(self, chapter: Chapter) -> list[Page]:
        doc = http.get_soup(chapter.url, headers=self.headers)
        return [Page(i, absurl(self.BASE, img.get("src")), self.BASE + "/")
                for i, img in enumerate(doc.select("picture img, .image-container img"))]


# ---------------------------------------------------------------- MangaKatana
class MangaKatana(_Custom):
    ID, NAME, BASE = "mangakatana", "MangaKatana", "https://mangakatana.com"

    def _list(self, doc) -> list[Manga]:
        out = []
        for el in doc.select("div#book_list > div.item"):
            a = el.select_one("div.text > h3 > a")
            img = el.select_one("img")
            out.append(Manga(self.id, absurl(self.BASE, a["href"]), own_text(a) or text(a),
                             absurl(self.BASE, img.get("src")) if img else None))
        return out

    def search(self, query: str, page: int = 1) -> list[Manga]:
        r = http.get(f"{self.BASE}/page/{page}", params={"search": query, "search_by": "book_name"}, headers=self.headers)
        doc = http.soup(r)
        if "/manga/" in str(r.url) and "/manga/page" not in str(r.url):  # single hit redirects to the title
            cover = doc.select_one("div.media div.cover img")
            return [Manga(self.id, str(r.url), text(doc.select_one("h1.heading")), absurl(self.BASE, cover.get("src")) if cover else None)]
        return self._list(doc)

    def popular(self, page: int = 1) -> list[Manga]:
        return self._list(http.get_soup(f"{self.BASE}/manga/page/{page}", headers=self.headers))

    SORTS = [("latest", "Latest updates"), ("new", "Newest"), ("numc", "Most chapters"), ("az", "A–Z")]

    def _browse(self, sort: str, page: int) -> list[Manga]:
        if sort == "az":
            return self.popular(page)
        params = {"filter": "1", "include_mode": "and", "chapters": "1", "order": sort}
        return self._list(http.get_soup(f"{self.BASE}/manga/page/{page}", params=params, headers=self.headers))

    def chapters(self, manga: Manga) -> list[Chapter]:
        doc = http.get_soup(manga.url, headers=self.headers)
        from .details import make
        desc = doc.select_one("div.summary > p") or doc.select_one("div.summary")
        manga.extra["details"] = make(desc.decode_contents() if desc else None,
                                      [text(a) for a in doc.select("div.info .genres a")],
                                      text(doc.select_one("div.info .status")), text(doc.select_one("div.info .author")))
        out = []
        for tr in doc.select("tr:has(.chapter)"):
            a = tr.select_one("a")
            out.append(Chapter(absurl(self.BASE, a["href"]), text(a), text(tr.select_one(".update_time")) or None, chapter_number(text(a))))
        return out

    def pages(self, chapter: Chapter) -> list[Page]:
        doc = http.get_soup(chapter.url, headers=self.headers)
        script = next((s.get_text() for s in doc.find_all("script") if "data-src" in s.get_text()), "")
        m = re.search(r"""data-src['"],\s*(\w+)""", script)
        if not m:
            return []
        arr = re.search(rf"var {m.group(1)}=\[([^\[]*)]", script)
        urls = re.findall(r"'([^']*)'", arr.group(1)) if arr else []
        return [Page(i, u, chapter.url) for i, u in enumerate(urls)]


CUSTOM_EN = [FlameComics, WeebCentral, MangaPill, TCBScans, MangaKatana]
