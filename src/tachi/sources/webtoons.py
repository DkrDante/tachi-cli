"""WEBTOONS (webtoons.com), English. Ported from keiyoushi's all/webtoons extension.

Listings and the reader are HTML on www.webtoons.com; the episode list comes from the
mobile site's JSON API. Canvas (fan-made) series use the same calls with a different type."""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from urllib.parse import parse_qs, quote_plus, urlparse

from .. import http
from ..models import Chapter, Manga, Page
from .base import Source, own_text, text
from .details import make

BASE = "https://www.webtoons.com"
MOBILE = "https://m.webtoons.com"
LANG = "en"
# the age gate and the GDPR banner otherwise replace the page
COOKIES = f"ageGatePass=true; locale={LANG}; needGDPR=false"

# season (group 4), a bonus/mini/special marker (group 6), episode number (group 11)
EPISODE_NO = re.compile(
    r"(?:(s(eason)?|saison|part|vol(ume)?)\s*\.?\s*(\d+).*?)?(.*?(mini|bonus|special).*?)?"
    r"(e(p(isode)?)?|ch(apter)?)\s*\.?\s*(\d+(\.\d+)?)", re.I)


def number_episodes(titles: list[str]) -> list[float]:
    """Chapter numbers for episodes in reading order, the way the extension does it: the number in
    the title, carried across seasons that restart at 1; bonus episodes slot in after the one before.
    If most titles have no number, number them 1, 2, 3..."""
    parsed: list[tuple[float, int] | None] = []
    for t in titles:
        m = EPISODE_NO.search(t)
        parsed.append((float(m.group(11)), int(m.group(4) or 1)) if m and not m.group(6) else None)
    if sum(p is None for p in parsed) > sum(p is not None for p in parsed):
        return [float(i + 1) for i in range(len(titles))]
    out: list[float] = []
    top, season, offset = 0.0, 1, 0.0
    for p in parsed:
        if p is None:
            out.append(round(out[-1] + 0.01, 2) if out else 0.0)
            continue
        n, s = p
        if s > season:
            season = s
            if n <= top:
                offset = top
        out.append(offset + n)
        top = max(top, out[-1])
    return out


class Webtoons(Source):
    SORTS = [("trending", "Trending"), ("popular", "Popular"), ("originals", "Originals"),
             ("canvas", "Canvas"), ("update", "Updated today")]
    SINGLE_PAGE = True

    def __init__(self, meta: dict | None = None):
        super().__init__({"id": "webtoons", "name": "WEBTOONS", "lang": LANG, "baseUrl": BASE,
                          "theme": "custom", **(meta or {})})

    @property
    def headers(self) -> dict:
        return {"Referer": BASE + "/", "Cookie": COOKIES}

    def _doc(self, url: str):
        return http.get_soup(url, headers=self.headers)

    def _cards(self, doc) -> list[Manga]:
        out, seen = [], set()
        for a in doc.select(".webtoon_list li a, .challenge_lst li a, ul.card_lst li a"):
            href = a.get("href") or ""
            title = text(a.select_one(".title, .subj"))
            if "title_no=" not in href or not title:
                continue
            url = href if href.startswith("http") else BASE + href
            if url in seen:
                continue
            seen.add(url)
            img = a.select_one("img")
            out.append(Manga(self.id, url, title, img.get("src") if img else None))
        return out

    def popular(self, page: int = 1) -> list[Manga]:
        return self._browse("trending", page)

    def _browse(self, sort: str, page: int) -> list[Manga]:
        if page > 1:
            return []
        if sort == "update":
            day = datetime.now().strftime("%A").lower()
            return self._cards(self._doc(f"{BASE}/{LANG}/originals/{day}?sortOrder=UPDATE"))
        return self._cards(self._doc(f"{BASE}/{LANG}/ranking/{sort}"))

    def search(self, query: str, page: int = 1) -> list[Manga]:
        if page > 1:  # the site only pages results inside one type; the first page has the best matches
            return []
        return self._cards(self._doc(f"{BASE}/{LANG}/search?keyword={quote_plus(query)}"))

    @staticmethod
    def _title_no(url: str) -> tuple[str, str]:
        u = urlparse(url)
        q = parse_qs(u.query)
        tid = (q.get("title_no") or q.get("titleNo") or [""])[0]
        if not tid:
            raise http.HttpError(f"WEBTOONS: no title number in {url}")
        parts = [p for p in u.path.split("/") if p]
        canvas = (len(parts) > 1 and parts[1] == "canvas") or (parts[:1] == ["challenge"])
        return tid, "canvas" if canvas else "webtoon"

    def details(self, manga: Manga) -> dict:
        if manga.extra.get("details"):
            return manga.extra["details"]
        doc = self._doc(manga.url)
        head = doc.select_one(".detail_header .info")
        aside = doc.select_one("#_asideDetail")
        authors = [own_text(a) for a in head.select(".author")] if head else []
        if head and not any(authors):
            authors = [own_text(head.select_one(".author_area"))]
        day = text(aside.select_one("p.day_info")) if aside else ""
        status = "Ongoing" if re.search(r"UP|EVERY", day) else "Completed" if re.search(r"END|COMPLETED", day) else None
        manga.extra["details"] = make(text(aside.select_one("p.summary")) if aside else None,
                                      [text(g) for g in head.select(".genre")] if head else [],
                                      status, authors, "Manhwa")
        title = text(doc.select_one("h1.subj, h3.subj"))
        if title:
            manga.title = title
        return manga.extra["details"]

    def chapters(self, manga: Manga) -> list[Chapter]:
        tid, kind = self._title_no(manga.url)
        params = {"pageSize": "99999"}
        if kind == "canvas":
            params["readingLanguageCode"] = LANG
        r = http.get(f"{MOBILE}/api/v1/{kind}/{tid}/episodes", params=params,
                     headers={"Referer": MOBILE + "/", "Cookie": COOKIES})
        episodes = r.json()["result"]["episodeList"]  # oldest first
        titles = [html.unescape(e["episodeTitle"]) for e in episodes]
        out = []
        for e, title, n in zip(episodes, titles, number_episodes(titles)):
            date = None
            if e.get("exposureDateMillis"):
                date = datetime.fromtimestamp(e["exposureDateMillis"] / 1000, timezone.utc).strftime("%Y-%m-%d")
            link = e["viewerLink"]
            name = title if re.search(r"\d", title) else f"{title} (ch. {n:g})"
            out.append(Chapter(link if link.startswith("http") else BASE + link, name, date, n))
        return out[::-1]  # newest first, like every other source

    def pages(self, chapter: Chapter) -> list[Page]:
        doc = self._doc(chapter.url)
        urls = [img.get("data-url") for img in doc.select("div#_imageList > img")]
        pages = [Page(i, str(u), BASE + "/") for i, u in enumerate(u for u in urls if u)]
        if not pages and "documentURL" in str(doc):
            raise http.HttpError("WEBTOONS: motion comics (animated episodes) aren't supported")
        return pages

    def manga_from_url(self, url: str) -> Manga:
        self._title_no(url)  # fails early on links without a series number
        slug = [p for p in urlparse(url).path.split("/") if p]
        return Manga(self.id, url, slug[-2].replace("-", " ").title() if len(slug) >= 3 else url)
