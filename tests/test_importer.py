import io
import json
import sqlite3
import zipfile

from tachi import importer
from tachi.models import Chapter, Manga


def _make_tmb(tmp_path):
    db_path = tmp_path / "tachimanga.db"
    db = sqlite3.connect(db_path)
    db.executescript("""
        CREATE TABLE Source (id BIGINT, name TEXT, lang TEXT, extension INT);
        CREATE TABLE Manga (id INTEGER PRIMARY KEY, url TEXT, title TEXT, thumbnail_url TEXT,
                            in_library BOOLEAN, source BIGINT);
        CREATE TABLE Chapter (id INTEGER PRIMARY KEY, url TEXT, name TEXT, chapter_number REAL, read BOOLEAN,
                              last_page_read INT, last_read_at BIGINT, manga INT);
        CREATE TABLE History (id INTEGER PRIMARY KEY, manga_id INT, last_chapter_id INT, last_read_at BIGINT,
                              is_delete BOOLEAN DEFAULT 0);
        INSERT INTO Source VALUES (1, 'Asura Scans', 'en', 1), (2, 'Webtoons.com', 'en', 2);
        -- the same series on two sources, plus an unrelated title only read (not in library/history)
        INSERT INTO Manga VALUES (10, '/series/solo', 'Solo Leveling', 'c1', 1, 1),
                                 (11, '/en/solo/list', 'Solo Leveling', 'c2', 0, 2),
                                 (12, '/series/other', 'Other Title', NULL, 0, 1);
        INSERT INTO Chapter VALUES (100, 'a', 'Chapter 1', 1, 1, 0, 1000, 10),
                                   (101, 'b', 'Chapter 2', 2, 1, 5, 2000, 10),
                                   (102, 'c', 'Episode 3', -1, 1, 7, 1767000000000, 11),  -- ms timestamp, no number
                                   (103, 'd', 'Chapter 9', 9, 1, 0, 50, 12);
        INSERT INTO History VALUES (1, 10, 101, 2000, 0), (2, 11, 102, 1767000000000, 0);
    """)
    db.commit()
    db.close()
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        z.write(db_path, "tachimanga.db")
    tmb = tmp_path / "backup.tmb"
    with zipfile.ZipFile(tmb, "w") as z:
        z.writestr("contents.zip", inner.getvalue())
        z.writestr("meta.json", "{}")
    return tmb


def test_read_backup_merges_sources_and_parses_numbers(tmp_path):
    items = {i.title: i for i in importer.read_backup(_make_tmb(tmp_path))}
    assert set(items) == {"Solo Leveling", "Other Title"}
    solo = items["Solo Leveling"]
    assert solo.in_library and solo.source_name == "Asura Scans"   # library copy kept
    assert solo.read_numbers == {1.0, 2.0, 3.0}                      # "Episode 3" parsed from its name
    assert (solo.last_name, solo.last_number, solo.last_page, solo.last_read_at) == ("Episode 3", 3.0, 7, 1767000000)
    other = items["Other Title"]                                     # only had read chapters
    assert other.last_name == "Chapter 9" and other.read_numbers == {9.0}


def test_apply_writes_library_and_history(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    it = importer.Item("Solo Leveling", "Asura Scans", "/series/solo", "c1", True,
                       read_numbers={1.0, 2.0}, last_number=2.0, last_name="Chapter 2", last_page=4, last_read_at=500)
    it.manga = Manga("asurascans", "https://x/comics/solo", "Solo Leveling", "c1")
    it.chapters = [Chapter(f"https://x/comics/solo/chapter/{n}", f"Chapter {n}", None, float(n)) for n in (3, 2, 1)]
    dup = importer.Item("Solo Leveling (Webtoon)", "Webtoons.com", "/w", None, False, read_numbers={3.0},
                        last_number=3.0, last_name="Chapter 3", last_page=1, last_read_at=900)
    dup.manga, dup.chapters = Manga("weebcentral", "https://y/solo", "Solo Leveling", None), it.chapters

    assert importer.apply([it, dup]) == {"library_added": 1, "history_added": 1}
    data = tmp_path / "data" / "tachi"
    lib = json.loads((data / "library.json").read_text())
    hist = json.loads((data / "history.json").read_text())
    assert [e["url"] for e in lib] == ["https://x/comics/solo"]
    assert len(lib[0]["known_chapters"]) == 3 and lib[0]["unread_new"] == 0
    (h,) = hist
    assert h["manga_url"] == "https://x/comics/solo" and h["chapter"] == "Chapter 3" and h["pos"] == 1.0
    assert sorted(h["read"]) == sorted(c.url for c in it.chapters) and h["at"] == 900

    # importing again changes nothing (no duplicates)
    assert importer.apply([it]) == {"library_added": 0, "history_added": 0}
