"""`tachi doctor`: check which sources still work, end to end.

Each source is walked the way a reader would use it: the popular list, one title's
chapters, one chapter's pages, then the first page image. The first step that fails
is reported, so a broken site says *where* it broke (Cloudflare on the listing,
renamed chapter markup, a dead image CDN...)."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass

from . import http
from .sources.base import Source

STEPS = ("popular", "chapters", "pages", "image")


@dataclass
class Result:
    source: str
    name: str
    theme: str
    ok: bool
    step: str = ""      # the step that failed ("" when ok)
    error: str = ""
    seconds: float = 0.0
    title: str = ""     # the title that was tried

    def as_dict(self) -> dict:
        return asdict(self)


def _short(e: Exception) -> str:
    msg = " ".join(str(e).split()) or type(e).__name__
    return msg if len(msg) <= 140 else msg[:137] + "..."


def check(src: Source) -> Result:
    t0 = time.monotonic()
    res = Result(src.id, src.name, src.theme or "custom", ok=False)
    step = "popular"
    try:
        items = src.popular(1)
        if not items:
            raise http.HttpError("no titles listed")
        step = "chapters"
        chapters = []
        for manga in items[:3]:  # the first title can be an announcement with no chapters yet
            res.title = manga.title
            chapters = src.chapters(manga)
            if chapters:
                break
        if not chapters:
            raise http.HttpError("no chapters found")
        step = "pages"
        pages = src.pages(chapters[-1])  # the oldest chapter: least likely to be paywalled or early access
        if not pages:
            raise http.HttpError("no pages found")
        step = "image"
        page = pages[0]
        r = http.get(page.image_url, headers={"Referer": page.referer or src.base_url + "/",
                                              "Accept": "image/avif,image/webp,image/*,*/*;q=0.8"},
                     api=src.api_images(page.image_url))
        ctype = r.headers.get("content-type", "")
        if ctype.startswith(("text/", "application/json")) or len(r.content) < 200:
            raise http.HttpError(f"got {ctype.split(';')[0] or 'an empty reply'}, not an image")
        res.ok = True
    except Exception as e:  # noqa: BLE001 - every failure is a result, not a crash
        res.step, res.error = step, _short(e)
    res.seconds = round(time.monotonic() - t0, 1)
    return res


def run(srcs: list[Source], workers: int = 12, on_result=None) -> list[Result]:
    out: list[Result] = []
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(srcs)))) as pool:
        futs = [pool.submit(check, s) for s in srcs]
        for fut in as_completed(futs):
            r = fut.result()
            out.append(r)
            if on_result:
                on_result(r)
    return sorted(out, key=lambda r: (r.ok, r.step, r.source))
