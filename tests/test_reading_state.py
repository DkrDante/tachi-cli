import ssl

from tachi import bookmarks
from tachi.config import load_history, mark_read, record_read, remove_history
from tachi.web.server import _chapters_left


def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))


def test_opening_a_chapter_does_not_mark_it_read(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    record_read("s", "m", "T", "c1", "Chapter 1", pos=0)
    (h,) = load_history()
    assert h["read"] == [] and h["done"] is False and h["chapter_url"] == "c1"

    record_read("s", "m", "T", "c1", "Chapter 1", pos=6.9, pages=7, finished=True,
                next_chapter={"url": "c2", "name": "Chapter 2"})
    (h,) = load_history()
    assert h["read"] == ["c1"] and h["done"] and h["next"]["url"] == "c2" and h["pages"] == 7

    # scrolling back up in a finished chapter keeps it finished
    record_read("s", "m", "T", "c1", "Chapter 1", pos=2.0)
    (h,) = load_history()
    assert h["done"] and h["next"]["url"] == "c2" and h["pos"] == 2.0

    # opening the next chapter: not done yet, chapter 1 stays read
    record_read("s", "m", "T", "c2", "Chapter 2", pos=0)
    (h,) = load_history()
    assert not h["done"] and h["next"] is None and h["read"] == ["c1"]


def test_mark_read_and_unread(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    # no history yet: marking creates an entry pointing at the newest marked chapter
    mark_read("s", "m", "T", None, ["c3", "c2", "c1"], True, {"url": "c3", "name": "Chapter 3", "next": {"url": "c4", "name": "Chapter 4"}})
    (h,) = load_history()
    assert set(h["read"]) == {"c1", "c2", "c3"} and h["chapter_url"] == "c3" and h["done"]
    mark_read("s", "m", "T", None, ["c3"], False)
    (h,) = load_history()
    assert set(h["read"]) == {"c1", "c2"} and not h["done"]
    remove_history("m")
    assert load_history() == []


def test_chapters_left():
    known = ["c5", "c4", "c3", "c2", "c1"]  # newest first
    assert _chapters_left(known, None) == 5
    assert _chapters_left(known, {"read": ["c1", "c2"], "chapter_url": "c2", "done": True}) == 3
    assert _chapters_left(known, {"read": ["c1", "c2"], "chapter_url": "c3", "done": False}) == 3  # c3 in progress
    assert _chapters_left(known, {"read": ["c1", "c2", "c3"], "chapter_url": "c3", "done": True}) == 2
    assert _chapters_left(known, {"read": ["c5"], "chapter_url": "c5", "done": True}) == 0
    assert _chapters_left([], None) is None


def test_bookmarks(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    b = bookmarks.add("s", "m", "T", None, "c1", "Chapter 1", 4, 4.3)
    bookmarks.add("s", "m", "T", None, "c1", "Chapter 1", 4, 4.5)  # same page: replaced, not duplicated
    bookmarks.add("s", "m", "T", None, "c2", "Chapter 2", 0)
    items = bookmarks.load()
    assert [(i["chapter_url"], i["page"]) for i in items] == [("c2", 0), ("c1", 4)]
    assert bookmarks.remove(b["id"]) and len(bookmarks.load()) == 1


def test_https_certificate(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    from cryptography import x509

    from tachi.web import tls

    ctx = tls.context(["192.168.1.4", "mac.local"])
    assert isinstance(ctx, ssl.SSLContext)
    chain = (tmp_path / "cfg" / "tachi" / "tls" / "server.crt").read_bytes()
    cert = x509.load_pem_x509_certificates(chain)[0]
    sans = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert "mac.local" in sans.get_values_for_type(x509.DNSName)
    assert (cert.not_valid_after_utc - cert.not_valid_before_utc).days <= 825  # iOS limit
    ca = x509.load_pem_x509_certificate(tls.ca_cert_path().read_bytes())
    ca.public_key().verify(cert.signature, cert.tbs_certificate_bytes,
                           __import__("cryptography.hazmat.primitives.asymmetric.ec", fromlist=["ECDSA"]).ECDSA(cert.signature_hash_algorithm))
    # same hosts: the certificate is reused, not re-issued
    before = chain
    tls.context(["mac.local", "192.168.1.4"])
    assert (tmp_path / "cfg" / "tachi" / "tls" / "server.crt").read_bytes() == before


def test_older_entries_are_not_assumed_finished():
    from tachi.config import entry_done
    assert not entry_done({"chapter_url": "c", "read": ["c"], "pos": 8.0})
    assert entry_done({"chapter_url": "c", "read": ["c"], "pos": 8.0, "done": True})
