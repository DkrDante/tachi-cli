"""MangaDex via its public API (keiyoushi's `all/mangadex` extension equivalent)."""

from __future__ import annotations

from .. import http
from ..models import Chapter, Manga, Page
from .base import Source

API = "https://api.mangadex.org"
UPLOADS = "https://uploads.mangadex.org"
RATINGS = ["safe", "suggestive", "erotica"]


def _title(attrs: dict, lang: str) -> str:
    t = attrs.get("title", {})
    if lang in t or "en" in t:
        return t.get(lang) or t["en"]
    for alt in attrs.get("altTitles", []):
        if lang in alt or "en" in alt:
            return alt.get(lang) or alt["en"]
    return next(iter(t.values()), "?")


class MangaDex(Source):
    def __init__(self, meta: dict):
        super().__init__({"baseUrl": "https://mangadex.org", "theme": "api", **meta})

    def _to_manga(self, item: dict) -> Manga:
        cover = next((r for r in item.get("relationships", []) if r["type"] == "cover_art"), None)
        cover_url = None
        if cover and cover.get("attributes"):
            cover_url = f"{UPLOADS}/covers/{item['id']}/{cover['attributes']['fileName']}.256.jpg"
        return Manga(self.id, f"{self.base_url}/title/{item['id']}", _title(item["attributes"], self.lang),
                     cover_url, {"md_id": item["id"]})

    def _list(self, params: dict) -> list[Manga]:
        p = [("limit", "20"), ("includes[]", "cover_art")] + [("contentRating[]", r) for r in RATINGS]
        p += list(params.items())
        r = http.get(f"{API}/manga", params=p, api=True).json()
        return [self._to_manga(m) for m in r.get("data", [])]

    def search(self, query: str, page: int = 1) -> list[Manga]:
        return self._list({"title": query, "offset": str((page - 1) * 20), "order[relevance]": "desc"})

    def popular(self, page: int = 1) -> list[Manga]:
        return self._list({"offset": str((page - 1) * 20), "order[followedCount]": "desc"})

    API_IMAGE_HOSTS = ("uploads.mangadex.org",)
    SORTS = [("followedCount", "Popular"), ("latestUploadedChapter", "Latest updates"), ("createdAt", "Newest"),
             ("rating", "Top rated"), ("title", "A–Z")]

    def _browse(self, sort: str, page: int) -> list[Manga]:
        return self._list({"offset": str((page - 1) * 20), f"order[{sort}]": "asc" if sort == "title" else "desc"})

    def filters(self) -> list[dict]:
        from .details import GENRE, STATUS, TYPE, TYPE_OPTIONS, cached, filter_def, opt

        def tags():
            data = http.get(f"{API}/manga/tag", api=True).json()["data"]
            return sorted((opt(t["id"], t["attributes"]["name"].get("en") or next(iter(t["attributes"]["name"].values())))
                           for t in data if t["attributes"]["group"] in ("genre", "theme")), key=lambda o: o["label"])
        g = cached("genres:mangadex", tags)
        return ([filter_def(GENRE, "Genre", g)] if g else []) + [
            filter_def(STATUS, "Status", [opt("ongoing", "Ongoing"), opt("completed", "Completed"), opt("hiatus", "Hiatus"),
                                          opt("cancelled", "Cancelled")]),
            filter_def(TYPE, "Type", TYPE_OPTIONS)]

    def _browse_filtered(self, sort: str, page: int, filters: dict) -> list[Manga]:
        params = [("offset", str((page - 1) * 20)), (f"order[{sort}]", "asc" if sort == "title" else "desc")]
        if filters.get("genre"):
            params.append(("includedTags[]", filters["genre"]))
        if filters.get("status"):
            params.append(("status[]", filters["status"]))
        if filters.get("type"):
            params.append(("originalLanguage[]", {"manhwa": "ko", "manhua": "zh", "manga": "ja"}[filters["type"]]))
        p = [("limit", "20"), ("includes[]", "cover_art")] + [("contentRating[]", r) for r in RATINGS] + params
        r = http.get(f"{API}/manga", params=p, api=True).json()
        return [self._to_manga(m) for m in r.get("data", [])]

    def details(self, manga: Manga) -> dict:
        if manga.extra.get("details"):
            return manga.extra["details"]
        from .details import make
        md_id = manga.extra.get("md_id") or manga.url.split("/title/", 1)[1].split("/", 1)[0]
        item = http.get(f"{API}/manga/{md_id}", params=[("includes[]", "author"), ("includes[]", "artist")], api=True).json()["data"]
        a = item["attributes"]
        desc = a.get("description") or {}
        people = [r["attributes"]["name"] for r in item.get("relationships", [])
                  if r["type"] in ("author", "artist") and r.get("attributes")]
        manga.extra["details"] = make(
            desc.get(self.lang) or desc.get("en") or next(iter(desc.values()), None),
            [t["attributes"]["name"].get("en") for t in a.get("tags", []) if t["attributes"]["group"] in ("genre", "theme")],
            a.get("status"), list(dict.fromkeys(people)),
            {"ko": "Manhwa", "zh": "Manhua", "zh-hk": "Manhua", "ja": "Manga"}.get(a.get("originalLanguage")))
        return manga.extra["details"]

    def manga_from_url(self, url: str) -> Manga:
        md_id = url.split("/title/", 1)[1].split("/", 1)[0]
        item = http.get(f"{API}/manga/{md_id}", params={"includes[]": "cover_art"}, api=True).json()["data"]
        return self._to_manga(item)

    def chapters(self, manga: Manga) -> list[Chapter]:
        md_id = manga.extra.get("md_id") or manga.url.split("/title/", 1)[1].split("/", 1)[0]
        out, offset, seen = [], 0, set()
        while True:
            params = [("limit", "500"), ("offset", str(offset)), ("translatedLanguage[]", self.lang),
                      ("order[chapter]", "desc"), ("includes[]", "scanlation_group")]
            params += [("contentRating[]", r) for r in RATINGS + ["pornographic"]]
            r = http.get(f"{API}/manga/{md_id}/feed", params=params, api=True).json()
            for c in r.get("data", []):
                a = c["attributes"]
                if a.get("externalUrl") or a.get("pages", 1) == 0:
                    continue  # hosted off-site (e.g. official publisher)
                key = (a.get("chapter"), a.get("volume"))
                if key in seen:
                    continue  # keep one scanlation per chapter
                seen.add(key)
                num = a.get("chapter")
                name = f"Ch. {num}" if num else "Oneshot"
                if a.get("volume"):
                    name = f"Vol. {a['volume']} {name}"
                if a.get("title"):
                    name += f" - {a['title']}"
                out.append(Chapter(f"{self.base_url}/chapter/{c['id']}", name, (a.get("publishAt") or "")[:10],
                                   float(num) if num and num.replace(".", "", 1).isdigit() else None,
                                   {"md_id": c["id"]}))
            offset += 500
            if offset >= r.get("total", 0):
                break
        return out

    def pages(self, chapter: Chapter) -> list[Page]:
        cid = chapter.extra.get("md_id") or chapter.url.rsplit("/", 1)[-1]
        r = http.get(f"{API}/at-home/server/{cid}", api=True).json()
        base, ch = r["baseUrl"], r["chapter"]
        return [Page(i, f"{base}/data/{ch['hash']}/{f}", None) for i, f in enumerate(ch["data"])]
