"""Series details (summary, genres, status, author, type) and catalogue filters, shared by the sources.

Details: a source's chapters() stores them in manga.extra["details"] when it already has the series page,
and Source.details() fetches them otherwise. html_details() reads the markup of the two big WordPress
themes (Madara, MangaThemesia) plus the common "Status: Ongoing" label layout most other sites use.
"""

from __future__ import annotations

import re
import threading
import time

from bs4 import BeautifulSoup

from .base import select, select_one, text

STATUS_WORDS = [("Completed", ("complete", "finished", "end")), ("Ongoing", ("ongoing", "on-going", "releasing", "publishing")),
                ("Hiatus", ("hiatus", "on hold", "on-hold", "paused")), ("Cancelled", ("cancel", "dropped", "discontinued")),
                ("Upcoming", ("upcoming", "coming soon", "coming_soon"))]


def norm_status(s: str | None) -> str | None:
    if not s:
        return None
    low = s.strip().lower()
    for label, words in STATUS_WORDS:
        if any(w in low for w in words):
            return label
    return s.strip().title()[:30] or None


def clean_text(html_or_text: str | None, limit: int = 2400) -> str | None:
    """Plain text with paragraph breaks, from HTML or text."""
    if not html_or_text:
        return None
    s = str(html_or_text)
    if "<" in s:
        soup = BeautifulSoup(s, "html.parser")
        for br in soup.find_all("br"):
            br.replace_with("\n")
        paras = [" ".join(p.get_text(" ").split()) for p in soup.find_all("p")]
        s = "\n\n".join(p for p in paras if p) or soup.get_text("\n")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n\n", s).strip()
    return (s[:limit].rsplit(" ", 1)[0] + "…" if len(s) > limit else s) or None


def make(description=None, genres=None, status=None, author=None, kind=None) -> dict:
    seen, gs = set(), []
    for g in genres or []:
        g = " ".join(str(g).split()).strip(" ,")
        if g and g.lower() not in seen and len(g) < 40:
            seen.add(g.lower())
            gs.append(g)
    flat = []
    for a in (author if isinstance(author, list) else [author]):
        flat += a if isinstance(a, list) else [a]
    author = ", ".join(dict.fromkeys(str(a).strip() for a in flat if a and str(a).strip())) or None
    return {"description": clean_text(description), "genres": gs[:20], "status": norm_status(status),
            "author": " ".join(author.split())[:120] if author else None,
            "type": (str(kind).strip().title() if kind else None)}


def _labelled(doc, *labels: str) -> str | None:
    """The value of a "Label: value" pair in lists/tables, e.g. <li><b>Status:</b> Ongoing</li>."""
    pat = re.compile(rf"^\s*(?:{'|'.join(labels)})\s*(?:\(s\))?\s*:?\s*(.+)$", re.I | re.S)
    for el in doc.select("li, tr, .imptdt, .fmed, .post-content_item, .infox .wd-full, p, div.flex"):
        t = " ".join(el.get_text(" ").split())
        if len(t) > 300:
            continue
        m = pat.match(t)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return None


def html_details(doc) -> dict:
    desc_el = select_one(doc, "div.description-summary div.summary__content, div.summary_content div.post-content_item > h5 + div, "
                              "div.summary_content div.manga-excerpt, .entry-content[itemprop=description], div.desc, "
                              "#noidungm, .summary__content, p.whitespace-pre-wrap, .series-synops, [itemprop=description]")
    desc = None
    if desc_el:
        desc = desc_el.decode_contents()
    if not desc:
        meta = doc.select_one("meta[property='og:description'], meta[name=description]")
        desc = meta.get("content") if meta else None
    genres = []
    for sel in ("div.genres-content a", "div.gnr a, .mgen a, .seriestugenre a", ".info .genres a, .summary_content .genres a"):
        genres = [text(a) for a in select(doc, sel)]  # the first layout that matches: menus elsewhere list every genre
        if genres:
            break
    if not genres:
        g = _labelled(doc, "genres?", "tags?", "categories")
        genres = [x for x in re.split(r"\s*[,/|]\s*", g or "") if x]
    status_el = select_one(doc, ".post-content_item:has(.summary-heading:-soup-contains('Status')) .summary-content, "
                                ".tsinfo .imptdt:-soup-contains('Status') i, .infotable tr:-soup-contains('Status') td:last-child")
    status = text(status_el) or _labelled(doc, "status")
    author_el = select_one(doc, "div.author-content > a, div.manga-authors > a, .tsinfo .imptdt:-soup-contains('Author') i, "
                                ".infotable tr:-soup-contains('Author') td:last-child, .fmed b:-soup-contains('Author') + span")
    author = text(author_el) or _labelled(doc, "authors?", "author\\(s\\)")
    if author:
        author = re.split(r"\s*/\s*(?:artists?|illustrators?)", author, flags=re.I)[0].strip(" /") or None
    kind_el = select_one(doc, ".tsinfo .imptdt:-soup-contains('Type') a, .infotable tr:-soup-contains('Type') td:last-child, "
                              ".post-content_item:has(.summary-heading:-soup-contains('Type')) .summary-content")
    kind = text(kind_el) or _labelled(doc, "type")
    if kind and len(kind) > 20:
        kind = None
    if desc:
        desc = re.sub(r"^\s*(?:summary|synopsis|description)\s*:?\s*", "", desc, flags=re.I)
    return make(desc, genres, status, author, kind)


# --------------------------------------------------------------------- filters
def opt(value: str, label: str) -> dict:
    return {"value": value, "label": label}


def filter_def(key: str, label: str, options: list[dict]) -> dict:
    return {"key": key, "label": label, "options": [opt("", "Any")] + options}


STATUS = "status"
TYPE = "type"
GENRE = "genre"
TYPE_OPTIONS = [opt("manhwa", "Manhwa"), opt("manhua", "Manhua"), opt("manga", "Manga")]

_cache: dict[str, tuple[float, object]] = {}
_lock = threading.Lock()


def cached(key: str, fn, ttl: float = 86400):
    """Genre lists change rarely: fetch once a day per site. A failed fetch is retried after 5 minutes."""
    with _lock:
        hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        value = fn()
    except Exception:  # noqa: BLE001 - no genre list is fine: the other filters still work
        value = []
        ttl_time = time.time() - ttl + 300
        with _lock:
            _cache[key] = (ttl_time, value)
        return value
    with _lock:
        _cache[key] = (time.time(), value)
    return value
