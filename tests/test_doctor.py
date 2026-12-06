from tachi import doctor
from tachi.models import Chapter, Manga, Page
from tachi.sources.base import Source


class Resp:
    def __init__(self, ctype, body):
        self.headers = {"content-type": ctype}
        self.content = body


class Site(Source):
    def __init__(self, sid, titles=1, chapters=1, pages=1):
        super().__init__({"id": sid, "name": sid, "baseUrl": "https://x"})
        self.n = (titles, chapters, pages)

    def search(self, q, page=1): return []
    def popular(self, page=1): return [Manga(self.id, f"https://x/{i}", f"T{i}") for i in range(self.n[0])]
    def chapters(self, m): return [Chapter(f"{m.url}/c{i}", f"Chapter {i}") for i in range(self.n[1])]
    def pages(self, c): return [Page(i, f"https://img/{i}.jpg") for i in range(self.n[2])]


def test_reports_the_first_step_that_fails(monkeypatch):
    monkeypatch.setattr(doctor.http, "get", lambda url, **kw: Resp("image/jpeg", b"x" * 500))
    results = {r.source: r for r in doctor.run([Site("good"), Site("empty", titles=0), Site("nochap", chapters=0),
                                                Site("nopages", pages=0)])}
    assert results["good"].ok and results["good"].step == ""
    assert (results["empty"].ok, results["empty"].step) == (False, "popular")
    assert results["nochap"].step == "chapters"
    assert results["nopages"].step == "pages"


def test_a_bot_check_page_is_not_an_image(monkeypatch):
    monkeypatch.setattr(doctor.http, "get", lambda url, **kw: Resp("text/html; charset=utf-8", b"<html>" * 100))
    [r] = doctor.run([Site("guarded")])
    assert not r.ok and r.step == "image" and "text/html" in r.error


def test_failures_sort_first(monkeypatch):
    monkeypatch.setattr(doctor.http, "get", lambda url, **kw: Resp("image/png", b"x" * 500))
    out = doctor.run([Site("a"), Site("b", titles=0)])
    assert [r.source for r in out] == ["b", "a"]
