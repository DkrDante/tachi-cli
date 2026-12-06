from tachi import library
from tachi.models import Chapter


class FakeSource:
    def __init__(self, chapters):
        self._chapters = chapters

    def chapters(self, manga):
        return list(self._chapters)


def test_new_chapters_go_to_the_updates_feed(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    chs = [Chapter(f"https://x/s/ch-{n}", f"Chapter {n}", None, float(n)) for n in (3, 2, 1)]
    library.save([{"source": "fake", "url": "https://x/s", "title": "Series", "cover": "c.jpg",
                   "known_chapters": [c.url for c in chs[1:]], "unread_new": 0, "tracking": {}}])
    import tachi.sources as sources
    monkeypatch.setattr(sources, "get", lambda sid: FakeSource(chs))

    assert library.last_check() == 0
    results = library.check_updates()
    assert [c.name for r in results for c in r.new] == ["Chapter 3"]

    feed = library.load_feed()
    assert [(f["title"], f["chapter"], f["chapter_url"], f["cover"]) for f in feed] == \
        [("Series", "Chapter 3", "https://x/s/ch-3", "c.jpg")]
    assert library.last_check() > 0
    assert library.load()[0]["unread_new"] == 1

    # a second check finds nothing new and doesn't duplicate the feed
    library.check_updates()
    assert len(library.load_feed()) == 1

    # a chapter found again later moves to the top instead of appearing twice
    chs.insert(0, Chapter("https://x/s/ch-4", "Chapter 4", None, 4.0))
    library.check_updates()
    assert [f["chapter"] for f in library.load_feed()] == ["Chapter 4", "Chapter 3"]
