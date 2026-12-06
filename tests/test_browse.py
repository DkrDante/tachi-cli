from tachi.models import Manga
from tachi.sources.base import Source


class Fake(Source):
    SORTS = [("hot", "Hot"), ("new", "Newest")]

    def __init__(self):
        super().__init__({"id": "fake", "name": "Fake", "baseUrl": "https://x"})
        self.calls = []

    def _browse(self, sort, page):
        self.calls.append((sort, page))
        return [Manga("fake", f"https://x/{sort}/{page}", "T")]

    def search(self, q, page=1): return []
    def popular(self, page=1): return []
    def chapters(self, m): return []
    def pages(self, c): return []


class OnePage(Fake):
    SINGLE_PAGE = True


def test_browse_uses_the_first_sort_when_unknown():
    f = Fake()
    f.browse("bogus", 2)
    f.browse("new", 1)
    assert f.calls == [("hot", 2), ("new", 1)]


def test_single_page_sites_stop_after_page_one():
    f = OnePage()
    assert f.browse("hot", 1) and f.browse("hot", 2) == []


def test_every_source_type_declares_sorts():
    from tachi import sources
    themes = {}
    for s in sources.all_sources().values():
        themes.setdefault(type(s).__name__, s)
    for name, s in themes.items():
        keys = [k for k, _ in s.sorts()]
        assert keys and len(keys) == len(set(keys)), name
