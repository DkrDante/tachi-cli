"""Python port of keiyoushi's `mangathemesia` multisrc theme (MangaReader WordPress theme)."""

from __future__ import annotations

import base64
import json
import re
from urllib.parse import quote_plus

from .. import http
from ..models import Chapter, Manga, Page
from .base import Source, absurl, chapter_number, img_url, select, select_one, text

DEFAULTS = {
    "mangaUrlDirectory": "/manga",
    "searchMangaSelector": ".utao .uta .imgu, .listupd .bs .bsx, .listo .bs .bsx",
    "seriesDetailsSelector": "div.bigcontent, div.animefull, div.main-info, div.postbody",
    "seriesTitleSelector": ".entry-title, .ts-breadcrumb li:last-child span",
    "seriesThumbnailSelector": ".infomanga > div[itemprop=image] img, .thumb img",
    "chapterListSelector": "div.bxcl li, div.cl li, #chapterlist li, ul li:has(div.chbox):has(div.eph-num)",
    "pageSelector": "div#readerarea img",
}

JSON_IMAGE_LIST = re.compile(r"""["']?(?:images|imageUrls)["']?\s*[:=]\s*(\[.*?])""", re.S)


class MangaThemesia(Source):
    def __init__(self, meta: dict):
        super().__init__(meta)
        self.o = {**DEFAULTS, **{k: v for k, v in meta.get("overrides", {}).items() if v is not None}}

    def _list(self, url: str) -> list[Manga]:
        doc = http.get_soup(url, headers=self.headers)
        out = []
        for el in select(doc, self.o["searchMangaSelector"]):
            a = el.find("a", href=True)
            if not a:
                continue
            title = a.get("title") or text(el.select_one(".tt, .bigor .tt")) or text(a)
            out.append(Manga(self.id, absurl(doc.url, a["href"]), title.strip(), img_url(doc.url, el.find("img"))))
        return out

    def search(self, query: str, page: int = 1) -> list[Manga]:
        return self._list(f"{self.base_url}{self.o['mangaUrlDirectory']}/?title={quote_plus(query)}&page={page}")

    def popular(self, page: int = 1) -> list[Manga]:
        return self._list(f"{self.base_url}{self.o['mangaUrlDirectory']}/?order=popular&page={page}")

    SORTS = [("popular", "Popular"), ("update", "Latest updates"), ("latest", "Newest"), ("title", "A–Z")]

    def _browse(self, sort: str, page: int) -> list[Manga]:
        return self._list(f"{self.base_url}{self.o['mangaUrlDirectory']}/?order={sort}&page={page}")

    def filters(self) -> list[dict]:
        from .details import GENRE, STATUS, TYPE, cached, filter_def, opt

        def genres():
            doc = http.get_soup(f"{self.base_url}{self.o['mangaUrlDirectory']}/", headers=self.headers)
            out = []
            for i in doc.select("ul.genrez li input"):
                lab = i.find_next("label")
                if i.get("value"):
                    out.append(opt(i["value"], lab.get_text(strip=True) if lab else i["value"]))
            return out
        g = cached(f"genres:{self.id}", genres)
        return ([filter_def(GENRE, "Genre", g)] if g else []) + [
            filter_def(STATUS, "Status", [opt("ongoing", "Ongoing"), opt("completed", "Completed"), opt("hiatus", "Hiatus")]),
            filter_def(TYPE, "Type", [opt("Manhwa", "Manhwa"), opt("Manhua", "Manhua"), opt("Manga", "Manga"), opt("Comic", "Comic")])]

    def _browse_filtered(self, sort: str, page: int, filters: dict) -> list[Manga]:
        from urllib.parse import urlencode
        params = [("order", sort), ("page", str(page))]
        if filters.get("status"):
            params.append(("status", filters["status"]))
        if filters.get("type"):
            params.append(("type", filters["type"]))
        if filters.get("genre"):
            params.append(("genre[]", filters["genre"]))
        return self._list(f"{self.base_url}{self.o['mangaUrlDirectory']}/?{urlencode(params)}")

    def chapters(self, manga: Manga) -> list[Chapter]:
        doc = http.get_soup(manga.url, headers=self.headers)
        details = select_one(doc, self.o["seriesDetailsSelector"]) or doc
        from .details import html_details
        manga.extra["details"] = html_details(details)
        if not manga.extra["details"]["description"]:
            manga.extra["details"] = html_details(doc)
        t = select_one(details, self.o["seriesTitleSelector"])
        if t and text(t):
            manga.title = text(t)
        if not manga.cover:
            manga.cover = img_url(doc.url, select_one(details, self.o["seriesThumbnailSelector"]))
        out = []
        for el in select(doc, self.o["chapterListSelector"]):
            a = el.find("a", href=True)
            if not a:
                continue
            name = text(el.select_one(".lch a, .chapternum")) or text(a)
            date = text(el.select_one(".chapterdate")) or None
            out.append(Chapter(absurl(doc.url, a["href"]), name, date, chapter_number(name)))
        return out

    def pages(self, chapter: Chapter) -> list[Page]:
        doc = http.get_soup(chapter.url, headers=self.headers)
        out = []
        for img in select(doc, self.o["pageSelector"]):
            url = img_url(doc.url, img)
            if url and not url.startswith("data:"):
                out.append(Page(len(out), url, doc.url))
        if out:
            return out
        # images injected by `ts_reader.run({...})`, sometimes as a base64 data: script
        script = doc.select_one('script[src^="data:text/javascript;base64,dHNfcmVhZGVyLnJ1bih7"]')
        source = base64.b64decode(script["src"].split(",", 1)[1]).decode() if script else ""
        if not source:
            source = next((s.get_text() for s in doc.find_all("script") if "ts_reader.run" in s.get_text()), "")
        m = JSON_IMAGE_LIST.search(source)
        if not m:
            return []
        try:
            urls = json.loads(m.group(1))
        except json.JSONDecodeError:
            return []
        return [Page(i, absurl(self.base_url + "/", u), doc.url) for i, u in enumerate(urls)]
