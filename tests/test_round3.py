"""Password sign-in, the certificate's limits, library/title-page agreement, details parsing, browse filters."""

from bs4 import BeautifulSoup

from tachi import library
from tachi.models import Chapter, Manga
from tachi.sources.base import Source
from tachi.sources.details import html_details, make, norm_status


def test_password_is_hashed_and_checked(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    from tachi.web import server
    assert not server.has_password()
    server.set_password("correct horse")
    raw = (tmp_path / "tachi" / "web.json").read_text()
    assert "correct horse" not in raw  # only a salted hash is stored
    assert server.check_password("correct horse")
    assert not server.check_password("wrong")
    assert not server.check_password("")
    server.set_password(None)
    assert not server.has_password() and not server.check_password("correct horse")


def test_login_limiter_blocks_after_repeated_failures():
    from tachi.web.server import _LoginLimiter
    lim = _LoginLimiter(tries=3, window=60)
    for _ in range(3):
        assert not lim.blocked("1.2.3.4")
        lim.failed("1.2.3.4")
    assert lim.blocked("1.2.3.4")
    assert not lim.blocked("5.6.7.8")  # per address


def test_ca_can_only_vouch_for_home_network_names(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    from cryptography import x509
    from tachi.web import tls
    tls.context(["Mac.local", "192.168.1.4"])
    ca = x509.load_pem_x509_certificate(tls.ca_cert_path().read_bytes())
    nc = ca.extensions.get_extension_for_class(x509.NameConstraints)
    assert nc.critical
    dns = {n.value for n in nc.value.permitted_subtrees if isinstance(n, x509.DNSName)}
    assert dns == {"local", "localhost", "ts.net"}
    assert any(isinstance(n, x509.IPAddress) and str(n.value) == "192.168.0.0/16" for n in nc.value.permitted_subtrees)


def test_title_page_list_updates_library_counts_and_feed(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    chs = [Chapter(f"https://x/s/ch-{n}", f"Chapter {n}", None, float(n)) for n in (3, 2, 1)]
    library.save([{"source": "fake", "url": "https://x/s", "title": "S", "cover": None,
                   "known_chapters": [c.url for c in chs[1:]], "unread_new": 0, "tracking": {}}])
    assert library.sync_chapters("https://x/s", chs) == 1
    e = library.load()[0]
    assert e["known_chapters"] == [c.url for c in chs] and e["unread_new"] == 1
    assert [f["chapter"] for f in library.load_feed()] == ["Chapter 3"]
    assert library.last_check() == 0  # one title's page isn't a full update check
    assert library.sync_chapters("https://x/s", chs) == 0  # nothing new the second time


def test_details_from_madara_and_label_layouts():
    madara = BeautifulSoup("""<div class="summary_content">
      <div class="post-content_item"><div class="summary-heading">Status</div><div class="summary-content">OnGoing</div></div>
      <div class="author-content"><a>Jane Doe</a></div>
      <div class="genres-content"><a>Action</a>, <a>Fantasy</a></div></div>
      <div class="description-summary"><div class="summary__content"><p>First.</p><p>Second.</p></div></div>
      <nav><a href="/manga-genre/romance/">Romance</a></nav>""", "html.parser")
    d = html_details(madara)
    assert d["status"] == "Ongoing" and d["author"] == "Jane Doe"
    assert d["genres"] == ["Action", "Fantasy"]  # not the site menu's genre links
    assert d["description"] == "First.\n\nSecond."
    labelled = BeautifulSoup("""<ul><li>Author(s): Kim</li><li>Type: Manhwa</li><li>Status: Complete</li>
      <li>Tags(s): Drama, Action</li></ul>""", "html.parser")
    d = html_details(labelled)
    assert (d["author"], d["type"], d["status"], d["genres"]) == ("Kim", "Manhwa", "Completed", ["Drama", "Action"])
    assert norm_status("COMING_SOON") == "Upcoming" and norm_status("DROPPED") == "Cancelled"
    assert make(author=[["A", "B"], "B", None])["author"] == "A, B"


class FilterSource(Source):
    SORTS = [("popular", "Popular")]

    def __init__(self):
        super().__init__({"id": "f", "name": "F", "baseUrl": "https://f"})
        self.calls = []

    def filters(self):
        return [{"key": "status", "label": "Status", "options": [{"value": "", "label": "Any"}, {"value": "done", "label": "Done"}]}]

    def _browse(self, sort, page):
        self.calls.append(("plain", sort))
        return []

    def _browse_filtered(self, sort, page, filters):
        self.calls.append(("filtered", filters))
        return []

    def search(self, query, page=1): return []
    def popular(self, page=1): return []
    def chapters(self, manga): return []
    def pages(self, chapter): return []


def test_browse_passes_only_known_filter_values():
    s = FilterSource()
    s.browse("popular", 1, {"status": "done", "genre": "x"})
    s.browse("popular", 1, {"status": "bogus"})
    s.browse("nope", 1, None)
    assert s.calls == [("filtered", {"status": "done"}), ("plain", "popular"), ("plain", "popular")]


def test_details_cached_on_the_manga():
    s = FilterSource()
    m = Manga("f", "https://f/x", "X", None, {"details": {"description": "cached"}})
    assert s.details(m)["description"] == "cached"
