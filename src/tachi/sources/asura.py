"""Asura Scans: port of keiyoushi's `en/asurascans` extension.

Search goes through api.asurascans.com; series and chapter pages are Astro
pages whose data sits in `props` attributes. Some page images are served as a
shuffled tile grid that has to be put back together.
"""

from __future__ import annotations

import io
import json
import re
from datetime import datetime, timezone

from .. import http
from ..models import Chapter, Manga, Page
from .base import Source

API = "https://api.asurascans.com/api"
RANDOM_SUFFIX = re.compile(r"-[a-z0-9]{8}$")


def _unwrap(v):
    """Astro serialises props as [type, value] pairs; strip them recursively."""
    if isinstance(v, list):
        if not v:
            return None
        if len(v) == 1 and isinstance(v[0], int):
            return None
        if len(v) == 2 and isinstance(v[0], int):
            return _unwrap(v[1])
        return [_unwrap(x) for x in v]
    if isinstance(v, dict):
        return {k: _unwrap(x) for k, x in v.items()}
    return v


def _astro_prop(doc, *keys: str) -> dict:
    el = doc.select_one("".join(f'[props*="{k}"]' for k in keys))
    if el is None:
        raise http.HttpError(f"Asura: page data {keys} not found (site changed?)")
    return _unwrap(json.loads(el["props"]))


def _num(n) -> str:
    return str(n).removesuffix(".0")


class AsuraScans(Source):
    def __init__(self, meta: dict | None = None):
        super().__init__({"id": "asurascans", "name": "Asura Scans", "lang": "en",
                          "baseUrl": "https://asurascans.com", "theme": "custom", **(meta or {})})

    def _list(self, params: dict) -> list[Manga]:
        r = http.get(f"{API}/series", params={"offset": "0", "limit": "20", **params}, headers=self.headers).json()
        return [Manga(self.id, self.base_url + m["public_url"], m["title"], m.get("cover") or m.get("coverUrl"))
                for m in r.get("data") or []]

    def search(self, query: str, page: int = 1) -> list[Manga]:
        return self._list({"search": query, "offset": str((page - 1) * 20)})

    def popular(self, page: int = 1) -> list[Manga]:
        return self._list({"sort": "popular", "order": "desc", "offset": str((page - 1) * 20)})

    SORTS = [("popular", "Popular"), ("update", "Latest updates"), ("latest", "Newest"), ("rating", "Top rated"),
             ("title", "A–Z")]

    def _browse(self, sort: str, page: int) -> list[Manga]:
        return self._list({"sort": sort, "order": "asc" if sort == "title" else "desc", "offset": str((page - 1) * 20)})

    def filters(self) -> list[dict]:
        from .details import GENRE, STATUS, TYPE, TYPE_OPTIONS, cached, filter_def, opt
        g = cached("genres:asura", lambda: [opt(x["slug"], x["name"]) for x in
                                             http.get(f"{API}/genres", headers=self.headers).json()["data"]])
        return ([filter_def(GENRE, "Genre", sorted(g, key=lambda o: o["label"]))] if g else []) + [
            filter_def(STATUS, "Status", [opt("ongoing", "Ongoing"), opt("completed", "Completed"), opt("hiatus", "Hiatus"),
                                          opt("dropped", "Dropped")]),
            filter_def(TYPE, "Type", TYPE_OPTIONS)]

    def _browse_filtered(self, sort: str, page: int, filters: dict) -> list[Manga]:
        params = {"sort": sort, "order": "asc" if sort == "title" else "desc", "offset": str((page - 1) * 20)}
        if filters.get("genre"):
            params["genres"] = filters["genre"]
        for k in ("status", "type"):
            if filters.get(k):
                params[k] = filters[k]
        return self._list(params)

    def _series_doc(self, url: str):
        r = http.get(url, headers=self.headers, ok404=True)
        if r.status_code == 404:  # the random suffix rotates; the bare slug redirects to the new one
            r = http.get(RANDOM_SUFFIX.sub("", url.rstrip("/")), headers=self.headers)
        return http.soup(r)

    def chapters(self, manga: Manga) -> list[Chapter]:
        doc = self._series_doc(manga.url)
        manga.url = doc.url
        try:
            details = _astro_prop(doc, "title", "description")
            manga.title = details.get("title") or manga.title
            manga.cover = manga.cover or details.get("coverUrl")
            from .details import make
            manga.extra["details"] = make(details.get("description"), [g.get("name") for g in details.get("genres") or []
                                                                       if isinstance(g, dict)],
                                          details.get("status"), [details.get("author"), details.get("artist")],
                                          details.get("type"))
        except http.HttpError:
            pass
        series_path = doc.url.split("/chapter/")[0].rstrip("/")
        now = datetime.now(timezone.utc)
        out = []
        for c in _astro_prop(doc, "chapters").get("chapters") or []:
            locked = bool(c.get("is_premium") or c.get("is_locked"))
            if c.get("early_access_until"):
                try:
                    locked |= datetime.fromisoformat(c["early_access_until"].replace("Z", "+00:00")) > now
                except ValueError:
                    pass
            if locked:
                continue  # premium / early access needs an Asura subscription
            n = _num(c["number"])
            name = f"Chapter {n}" + (f" - {c['title']}" if c.get("title") else "")
            out.append(Chapter(f"{series_path}/chapter/{n}", name, (c.get("created_at") or "")[:10], float(c["number"])))
        return out

    def pages(self, chapter: Chapter) -> list[Page]:
        doc = http.get_soup(chapter.url, headers=self.headers)
        try:
            pages = _astro_prop(doc, "pages").get("pages") or []
        except http.HttpError:
            pages = []
        if not pages:
            raise http.HttpError("No free pages for this chapter (premium chapters need an Asura subscription)")
        out = []
        for i, p in enumerate(pages):
            extra = {}
            if p.get("tiles"):
                extra = {"tiles": p["tiles"], "cols": p.get("tile_cols") or 4, "rows": p.get("tile_rows") or 5}
            out.append(Page(i, p["url"], self.base_url + "/", extra))
        return out

    def process_image(self, page: Page, body: bytes, ctype: str) -> tuple[bytes, str]:
        if not page.extra.get("tiles"):
            return body, ctype
        return descramble(body, page.extra["tiles"], page.extra["cols"], page.extra["rows"]), "image/webp"

    def manga_from_url(self, url: str) -> Manga:
        slug = url.split("/comics/", 1)[1].split("/", 1)[0] if "/comics/" in url else url.rstrip("/").rsplit("/", 1)[-1]
        return Manga(self.id, f"{self.base_url}/comics/{slug}", RANDOM_SUFFIX.sub("", slug).replace("-", " ").title())


def descramble(body: bytes, tiles: list[int], cols: int, rows: int) -> bytes:
    """Tile w of the served image belongs at position tiles[w] (same as the Kotlin interceptor)."""
    from PIL import Image

    src = Image.open(io.BytesIO(body))
    tw, th = src.width // cols, src.height // rows
    out = Image.new(src.mode if src.mode in ("RGB", "RGBA") else "RGB", (tw * cols, th * rows))
    for w, j in enumerate(tiles):
        sx, sy = (w % cols) * tw, (w // cols) * th
        dx, dy = (j % cols) * tw, (j // cols) * th
        out.paste(src.crop((sx, sy, sx + tw, sy + th)), (dx, dy))
    buf = io.BytesIO()
    out.save(buf, "WEBP", quality=95)
    return buf.getvalue()
