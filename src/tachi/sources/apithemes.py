"""Ports of two JSON-API site themes from keiyoushi's lib-multisrc:

- iken   (Vortex Scans, Hive Scans, Nyx Scans, Orion Scans, Magus Manga, ...):
          api.<host>/api/{query,post,chapters,chapter}
- mangak (MangaK, ToonTop, Comizy): api.<host>/titles/... plus Next.js page data
"""

from __future__ import annotations

import json
import re
from urllib.parse import urlparse

from .. import http
from ..models import Chapter, Manga, Page
from .base import Source, chapter_number

_NUM = re.compile(r"\d+")


def _fmt_num(n) -> str:
    return f"{float(n):g}"


class Iken(Source):
    PER_PAGE = 18

    def __init__(self, meta: dict):
        super().__init__(meta)
        self.o = meta.get("overrides", {})
        host = urlparse(self.base_url).netloc
        self.api = f"https://api.{host}/api"

    @property
    def headers(self) -> dict:
        return {"Referer": self.base_url + "/", "Origin": self.base_url}

    def _get(self, path: str, **params):
        return http.get(f"{self.api}/{path}", params=params, headers=self.headers, api=True).json()

    SORTS = [("totalViews", "Popular"), ("lastChapterAddedAt", "Latest updates"), ("createdAt", "Newest"),
             ("postTitle", "A–Z")]

    def _list(self, query: str, page: int, order: str | None, extra: dict | None = None) -> list[Manga]:
        params = {"perPage": str(self.PER_PAGE), "searchTerm": query.strip(), "page": str(page), **(extra or {})}
        if order:
            params["orderBy"] = order
            params["orderDirection"] = "asc" if order == "postTitle" else "desc"
        out = []
        for p in self._get("query", **params).get("posts") or []:
            if p.get("isNovel") or str(p.get("seriesType", "")).lower() == "novel":
                continue
            out.append(Manga(self.id, f"{self.base_url}/series/{p['slug']}", p["postTitle"], p.get("featuredImage"),
                             {"id": p["id"], "slug": p["slug"]}))
        return out

    def search(self, query: str, page: int = 1) -> list[Manga]:
        return self._list(query, page, None)

    def popular(self, page: int = 1) -> list[Manga]:
        return self._list("", page, "totalViews")

    def _browse(self, sort: str, page: int) -> list[Manga]:
        return [m for m in self._list("", page, sort) if m.title.strip()]

    def filters(self) -> list[dict]:
        from .details import GENRE, STATUS, TYPE, cached, filter_def, opt
        g = cached(f"genres:{self.id}", lambda: [opt(str(x["id"]), x["name"]) for x in self._get("genres")])
        return ([filter_def(GENRE, "Genre", sorted(g, key=lambda o: o["label"]))] if g else []) + [
            filter_def(STATUS, "Status", [opt("ONGOING", "Ongoing"), opt("COMPLETED", "Completed"), opt("DROPPED", "Dropped"),
                                          opt("CANCELLED", "Cancelled"), opt("COMING_SOON", "Coming soon")]),
            filter_def(TYPE, "Type", [opt("MANHWA", "Manhwa"), opt("MANHUA", "Manhua"), opt("MANGA", "Manga")])]

    def _browse_filtered(self, sort: str, page: int, filters: dict) -> list[Manga]:
        extra = {"genreIds": filters.get("genre"), "seriesStatus": filters.get("status"), "seriesType": filters.get("type")}
        return [m for m in self._list("", page, sort, {k: v for k, v in extra.items() if v}) if m.title.strip()]

    def _slug(self, url: str) -> str:
        path = urlparse(url).path.strip("/").split("/")
        return path[1] if len(path) >= 2 and path[0] == "series" else path[-1]

    def chapters(self, manga: Manga) -> list[Chapter]:
        slug = self._slug(manga.url)
        data = self._get("post", postSlug=slug)
        post = data["post"]
        if post.get("isNovel"):
            raise http.HttpError("Novels aren't supported")
        manga.title = post.get("postTitle") or manga.title
        manga.cover = manga.cover or post.get("featuredImage")
        from .details import make
        manga.extra["details"] = make(post.get("postContent"), [g.get("name") for g in post.get("genres") or []],
                                      post.get("seriesStatus"), [post.get("author"), post.get("artist")],
                                      post.get("seriesType"))
        manga.url = f"{self.base_url}/series/{slug}"
        chs = post.get("chapters") or []
        if (data.get("totalChapterCount") or 0) > len(chs):  # the post endpoint truncates; use the full list
            chs = self._get("chapters", postId=post["id"])["post"]["chapters"]
        out = []
        for c in chs:
            locked = c.get("isLocked") or c.get("isTimeLocked") or (c.get("price") and not c.get("chapterPurchased"))
            if locked:
                continue  # needs coins / early access on the site
            num = _fmt_num(c["number"])
            name = f"Chapter {num}" + (f" - {c['title']}" if c.get("title") else "")
            out.append(Chapter(f"{self.base_url}/series/{slug}/{c['slug']}", name, (c.get("createdAt") or "")[:10],
                               float(c["number"]), {"id": c["id"]}))
        out.sort(key=lambda ch: ch.number or 0, reverse=True)
        return out

    def pages(self, chapter: Chapter) -> list[Page]:
        cid = chapter.extra.get("id")
        if cid is None:  # a bare URL (e.g. from history): look the id up from the series
            series = chapter.url.rsplit("/", 1)[0]
            want = chapter.url.rstrip("/").rsplit("/", 1)[-1]
            match = next((c for c in self.chapters(Manga(self.id, series, "")) if c.url.endswith("/" + want)), None)
            if not match:
                raise http.HttpError("Chapter not found (it may be locked)")
            cid = match.extra["id"]
        data = self._get("chapter", chapterId=cid)["chapter"]
        if data.get("isLockedByCoins") or data.get("isPermanentlyLocked") or data.get("isShortLinkLocked"):
            raise http.HttpError("This chapter is locked on the site")
        imgs = data.get("images") or []
        if self.o.get("sortPagesByFilename"):
            def key(p):
                m = _NUM.search(p["url"].rsplit("/", 1)[-1])
                return int(m.group()) if m else 1 << 30
            imgs = sorted(imgs, key=key)
        else:
            imgs = sorted(imgs, key=lambda p: p.get("order") if p.get("order") is not None else 1 << 30)
        return [Page(i, p["url"].replace(" ", "%20"), self.base_url + "/") for i, p in enumerate(imgs)]

    def manga_from_url(self, url: str) -> Manga:
        slug = self._slug(url)
        return Manga(self.id, f"{self.base_url}/series/{slug}", slug.replace("-", " ").title())


class MangaK(Source):
    FALLBACK_IMAGE_HOST = "rx.rzyn.net"

    def __init__(self, meta: dict):
        super().__init__(meta)
        self.o = meta.get("overrides", {})
        self.api = "https://api." + urlparse(self.base_url).netloc

    def _list(self, params: dict) -> list[Manga]:
        r = http.get(f"{self.api}/titles/search", params={"limit": "24", **params}, headers=self.headers, api=True).json()
        return [Manga(self.id, self._abs(m["url"]), m["name"], m.get("cover"), {"id": m["id"]})
                for m in r["data"]["items"]]

    def _abs(self, url: str) -> str:
        return url if url.startswith("http") else self.base_url + "/" + url.lstrip("/")

    def search(self, query: str, page: int = 1) -> list[Manga]:
        q = "".join(ch for ch in query if ch.isalnum() or ch == " ").strip()[:50]
        return self._list({"q": q, "page": str(page)})

    def popular(self, page: int = 1) -> list[Manga]:
        return self._list({"sort": "views_today", "page": str(page)})

    SORTS = [("views_today", "Trending today"), ("views", "Most viewed"), ("latest", "Latest updates"),
             ("rating", "Top rated")]

    def _browse(self, sort: str, page: int) -> list[Manga]:
        return self._list({"sort": sort, "page": str(page)})

    def filters(self) -> list[dict]:
        from .details import GENRE, STATUS, TYPE, TYPE_OPTIONS, cached, filter_def, opt
        g = cached(f"genres:{self.id}", lambda: [opt(x["slug"], x["name"]) for x in http.get(
            f"{self.api}/genres", headers=self.headers, api=True).json()["data"]["items"]])
        return ([filter_def(GENRE, "Genre", g)] if g else []) + [
            filter_def(STATUS, "Status", [opt("ongoing", "Ongoing"), opt("completed", "Completed"), opt("hiatus", "Hiatus"),
                                          opt("cancelled", "Cancelled")]),
            filter_def(TYPE, "Type", TYPE_OPTIONS)]

    def _browse_filtered(self, sort: str, page: int, filters: dict) -> list[Manga]:
        params = {"sort": sort, "page": str(page)}
        if filters.get("genre"):
            params["genres"] = filters["genre"]
        for k in ("status", "type"):
            if filters.get(k):
                params[k] = filters[k]
        return self._list(params)

    def details(self, manga: Manga) -> dict:
        if manga.extra.get("details"):
            return manga.extra["details"]
        from .details import make
        info = self._next_data(manga.url).get("initialManga") or {}
        names = lambda xs: [x.get("name") for x in xs or [] if isinstance(x, dict)]  # noqa: E731
        manga.extra["details"] = make(info.get("summary"), names(info.get("genres")) + names(info.get("formats")),
                                      info.get("status"), names(info.get("authors")),
                                      (info.get("type") or {}).get("name") if isinstance(info.get("type"), dict) else info.get("type"))
        return manga.extra["details"]

    def _next_data(self, url: str) -> dict:
        doc = http.get_soup(url, headers=self.headers)
        el = doc.select_one("script#__NEXT_DATA__")
        if el is None:
            raise http.HttpError(f"{self.name}: page data not found (site changed?)")
        return json.loads(el.string or el.get_text())["props"]["pageProps"]

    def chapters(self, manga: Manga) -> list[Chapter]:
        manga.url = self._abs(urlparse(manga.url).path.split("#")[0]) if manga.url.startswith("http") else self._abs(manga.url)
        mid = manga.extra.get("id")
        if not mid:
            info = self._next_data(manga.url).get("initialManga") or {}
            mid = info.get("id")
            manga.title = info.get("name") or manga.title
            manga.cover = manga.cover or info.get("cover")
            if not mid:
                raise http.HttpError(f"{self.name}: title not found")
        r = http.get(f"{self.api}/titles/{mid}/chapters", headers=self.headers, api=True).json()
        out = []
        for c in r["data"]["chapters"]:
            # the API's "number" is the list position; the chapter number is in the name
            out.append(Chapter(self._abs(c["url"]), c["name"], (c.get("updated_at") or "")[:10],
                               chapter_number(c["name"])))
        return out

    def pages(self, chapter: Chapter) -> list[Page]:
        imgs = (self._next_data(chapter.url).get("initialChapter") or {}).get("images") or []
        if not imgs:
            raise http.HttpError("No pages found for this chapter")
        return [Page(i, u, self.base_url + "/") for i, u in enumerate(imgs)]

    def manga_from_url(self, url: str) -> Manga:
        slug = urlparse(url).path.strip("/").split("/")[0]
        return Manga(self.id, f"{self.base_url}/{slug}", slug.replace("-", " ").title())
