"""Python port of keiyoushi's `madara` multisrc theme (WP Manga / Madara WordPress sites)."""

from __future__ import annotations

import base64
import hashlib
import json
from urllib.parse import quote_plus, urlparse

from .. import http
from ..models import Chapter, Manga, Page
from .base import Source, absurl, chapter_number, img_url, own_text, select, select_one, text

DEFAULTS = {
    "mangaSubString": "manga",
    "chapterMode": "MangaPage",
    "filterNonMangaItems": True,
    "ajaxTemplate": "madara-core/content/content-archive",
    "archiveSelector": "div.page-item-detail, .manga__item, .c-tabs-item__content",
    "searchCardSelector": ".c-tabs-item__content",
    "archiveTitleSelector": None,
    "archiveUrlSelector": ".post-title a",
    "mangaDetailsSelectorTitle": "div.post-title h3, div.post-title h1, #manga-title > h1",
    "mangaDetailsSelectorThumbnail": "div.summary_image img",
    "chapterListSelector": "li.wp-manga-chapter",
    "chapterNameSelector": None,
    "chapterUrlSelector": "a",
    "chapterDateSelector": "span.chapter-release-date",
    "chapterAjaxPaginatedParam": "t",
    "pageListParseSelector": "div.page-break, li.blocks-gallery-item, .reading-content .text-left:not(:has(.blocks-gallery-item))",
    "searchQueryParameter": "s",
    "orderQueryParameter": "m_orderby",
}

XHR = {"X-Requested-With": "XMLHttpRequest"}


class Madara(Source):
    def __init__(self, meta: dict):
        super().__init__(meta)
        self.o = {**DEFAULTS, **{k: v for k, v in meta.get("overrides", {}).items() if v is not None}}
        self.ajax_browse = self.o.get("baseClass", "Madara") == "Madara"

    # ---------------------------------------------------------------- listing
    def _archive(self, doc) -> list[Manga]:
        out, seen = [], set()
        for el in select(doc, self.o["archiveSelector"]):
            link = select_one(el, self.o["archiveUrlSelector"])
            if not link or not link.get("href"):
                continue
            url = absurl(doc.url, link["href"])
            if url in seen:
                continue
            seen.add(url)
            title_el = select_one(el, self.o["archiveTitleSelector"]) if self.o["archiveTitleSelector"] else link
            out.append(Manga(self.id, url, text(title_el), img_url(doc.url, el.find("img"))))
        return out

    def _ajax_list(self, page: int, query: str = "", sort_key: str | None = None) -> list[Manga]:
        data = {
            "action": "madara_load_more",
            "page": str(page - 1),
            "template": self.o["ajaxTemplate"],
            "vars[paged]": "1",
            "vars[template]": "archive",
            "vars[posts_per_page]": "25",
            "vars[post_type]": "wp-manga",
            "vars[post_status]": "publish",
            "vars[manga_archives_item_layout]": "big_thumbnail",
        }
        if self.o["filterNonMangaItems"]:
            data["vars[meta_query][0][key]"] = "_wp_manga_chapter_type"
            data["vars[meta_query][0][value]"] = "manga"
        if sort_key:
            data |= {"vars[orderby]": "meta_value_num", "vars[meta_key]": sort_key, "vars[order]": "DESC"}
        if query:
            data["vars[s]"] = query
        r = http.post(f"{self.base_url}/wp-admin/admin-ajax.php", data=data, headers=self.headers | XHR)
        return self._archive(http.soup(r))

    def _html_search(self, query: str, page: int) -> list[Manga]:
        paged = f"page/{page}/" if page > 1 else ""
        q = self.o["searchQueryParameter"]
        doc = http.get_soup(f"{self.base_url}/{paged}?{q}={quote_plus(query)}&post_type=wp-manga", headers=self.headers)
        found = self._archive(doc)
        if found:
            return found
        out = []
        for el in select(doc, self.o["searchCardSelector"]):
            link = select_one(el, self.o["archiveUrlSelector"])
            if link and link.get("href"):
                out.append(Manga(self.id, absurl(doc.url, link["href"]), text(link), img_url(doc.url, el.find("img"))))
        return out

    def search(self, query: str, page: int = 1) -> list[Manga]:
        if self.ajax_browse:
            try:
                found = self._ajax_list(page, query)
                if found:
                    return found
            except http.HttpError:
                pass
        return self._html_search(query, page)

    def popular(self, page: int = 1) -> list[Manga]:
        if self.ajax_browse:
            try:
                found = self._ajax_list(page, sort_key="_wp_manga_views")
                if found:
                    return found
            except http.HttpError:
                pass
        paged = f"page/{page}/" if page > 1 else ""
        doc = http.get_soup(f"{self.base_url}/{self.o['mangaSubString']}/{paged}?{self.o['orderQueryParameter']}=views", headers=self.headers)
        return self._archive(doc)

    SORTS = [("views", "Most viewed"), ("latest", "Latest updates"), ("trending", "Trending"),
             ("rating", "Top rated"), ("new-manga", "Newest"), ("alphabet", "A–Z")]

    def filters(self) -> list[dict]:
        from .details import GENRE, STATUS, cached, filter_def, opt

        def genres():
            doc = http.get_soup(f"{self.base_url}/", params={"s": "", "post_type": "wp-manga"}, headers=self.headers)
            out = []
            for i in doc.select("input[name='genre[]']"):
                label = i.find_parent("div").get_text(" ", strip=True) if i.find_parent("div") else ""
                if i.get("value"):
                    out.append(opt(i["value"], label or i["value"].replace("-", " ").title()))
            return out
        fs = [filter_def(STATUS, "Status", [opt("on-going", "Ongoing"), opt("end", "Completed"), opt("on-hold", "On hold"),
                                             opt("canceled", "Cancelled"), opt("upcoming", "Upcoming")])]
        g = cached(f"genres:{self.id}", genres)
        return ([filter_def(GENRE, "Genre", g)] if g else []) + fs

    def _browse_filtered(self, sort: str, page: int, filters: dict) -> list[Manga]:
        params = {"s": "", "post_type": "wp-manga", self.o["orderQueryParameter"]: sort}
        if filters.get("genre"):
            params["genre[]"] = filters["genre"]
        if filters.get("status"):
            params["status[]"] = filters["status"]
        paged = f"page/{page}/" if page > 1 else ""
        return self._archive(http.get_soup(f"{self.base_url}/{paged}", params=params, headers=self.headers))

    def _browse(self, sort: str, page: int) -> list[Manga]:
        if sort == "views":
            return self.popular(page)
        paged = f"page/{page}/" if page > 1 else ""
        doc = http.get_soup(f"{self.base_url}/{self.o['mangaSubString']}/{paged}?{self.o['orderQueryParameter']}={sort}",
                            headers=self.headers)
        return self._archive(doc)

    # --------------------------------------------------------------- chapters
    def _parse_chapters(self, doc) -> list[Chapter]:
        out = []
        for el in select(doc, self.o["chapterListSelector"]):
            link = select_one(el, self.o["chapterUrlSelector"])
            href = (link.get("href") or "").strip() if link else ""
            if not href or href.startswith(("#", "javascript:")):
                continue  # locked/premium chapter
            name_el = select_one(el, self.o["chapterNameSelector"]) if self.o["chapterNameSelector"] else link
            name = own_text(name_el) or text(name_el)
            date_el = select_one(el, self.o["chapterDateSelector"])
            date = text(date_el) or None
            if date_el is not None and not date and date_el.find("a", title=True):
                date = date_el.find("a", title=True)["title"]
            out.append(Chapter(absurl(doc.url, href), name, date, chapter_number(name)))
        return out

    def _manga_id(self, doc) -> str | None:
        holder = doc.select_one("[id^=manga-chapters-holder]")
        if holder and holder.get("data-id"):
            return holder["data-id"]
        el = doc.select_one("[data-post-id]")
        return el["data-post-id"] if el else None

    def chapters(self, manga: Manga) -> list[Chapter]:
        doc = http.get_soup(manga.url, headers=self.headers)
        from .details import html_details
        manga.extra["details"] = html_details(doc)
        if not manga.cover:
            manga.cover = img_url(doc.url, select_one(doc, self.o["mangaDetailsSelectorThumbnail"]))
        title_el = select_one(doc, self.o["mangaDetailsSelectorTitle"])
        if title_el and own_text(title_el):
            manga.title = own_text(title_el)
        path = urlparse(doc.url).path.rstrip("/")
        ajax_url = f"{self.base_url}{path}/ajax/chapters/"
        hdrs = self.headers | XHR | {"Referer": doc.url}

        def page_mode():
            return self._parse_chapters(doc)

        def manga_ajax():
            return self._parse_chapters(http.soup(http.post(ajax_url, headers=hdrs)))

        def admin_ajax():
            mid = self._manga_id(doc)
            if not mid:
                return []
            r = http.post(f"{self.base_url}/wp-admin/admin-ajax.php", headers=hdrs,
                          data={"action": "manga_get_chapters", "manga": mid})
            return self._parse_chapters(http.soup(r))

        def paginated():
            result, last, n = [], None, 1
            while n < 200:
                r = http.post(f"{ajax_url}?{self.o['chapterAjaxPaginatedParam']}={n}", headers=hdrs, ok404=True)
                if r.status_code == 404:
                    break
                chs = self._parse_chapters(http.soup(r))
                if not chs or chs[-1].url == last:
                    break
                result += chs
                last, n = chs[-1].url, n + 1
            return result

        def query_mode():
            slug = path.rsplit("/", 1)[-1]
            r = http.post(f"{self.base_url}/index.php", headers=hdrs,
                          data={"manga-core": slug, "manga_ajax": "1", "maction": "get_chapters"})
            return self._parse_chapters(http.soup(r))

        modes = {"MangaPage": page_mode, "MangaAjax": manga_ajax, "AdminAjax": admin_ajax,
                 "MangaAjaxPaginated": paginated, "MangaAjaxQuery": query_mode}
        preferred = self.o["chapterMode"]
        # the declared mode first, then the others: sites drift between modes over time
        order = [preferred] + [m for m in ("MangaPage", "MangaAjax", "AdminAjax") if m != preferred]
        last_err = None
        for mode in order:
            try:
                chs = modes.get(mode, page_mode)()
            except http.HttpError as e:
                last_err = e
                continue
            if chs:
                return chs
        if last_err:
            raise last_err
        return []

    # ------------------------------------------------------------------ pages
    def pages(self, chapter: Chapter) -> list[Page]:
        doc = http.get_soup(chapter.url, headers=self.headers)
        if doc.select_one("#single-pager"):
            sep = "&" if "?" in chapter.url else "?"
            doc = http.get_soup(f"{chapter.url}{sep}style=list", headers=self.headers)
        protector = doc.select_one("#chapter-protector-data")
        if protector is not None:
            return [Page(i, u, doc.url) for i, u in enumerate(_decrypt_protector(protector))]
        out = []
        for el in select(doc, self.o["pageListParseSelector"]):
            img = el if el.name == "img" else el.find("img")
            url = img_url(doc.url, img)
            if url:
                out.append(Page(len(out), url, doc.url))
        if not out and doc.select_one(".content-blocked.login-required"):
            raise http.HttpError("This chapter requires logging in on the site")
        return out


def _decrypt_protector(el) -> list[str]:
    """WP Manga 'chapter protector': CryptoJS AES (OpenSSL EVP_BytesToKey, MD5)."""
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    src = el.get("src", "")
    script = base64.b64decode(src.split(",", 1)[1]).decode() if src.startswith("data:text/javascript;base64,") else el.get_text()
    password = script.split("wpmangaprotectornonce='", 1)[1].split("';", 1)[0].encode()
    data = json.loads(script.split("chapter_data='", 1)[1].split("';", 1)[0].replace("\\/", "/"))
    salt = bytes.fromhex(data["s"])
    key_iv, prev = b"", b""
    while len(key_iv) < 48:
        prev = hashlib.md5(prev + password + salt).digest()
        key_iv += prev
    dec = Cipher(algorithms.AES(key_iv[:32]), modes.CBC(key_iv[32:48])).decryptor()
    raw = dec.update(base64.b64decode(data["ct"])) + dec.finalize()
    unpad = padding.PKCS7(128).unpadder()
    plain = (unpad.update(raw) + unpad.finalize()).decode()
    return json.loads(json.loads(plain))
