from bs4 import BeautifulSoup

from tachi.gen_sources import _parse_gradle, _parse_overrides
from tachi.sources.base import chapter_number, css, img_url, select

GRADLE = '''
keiyoushi {
    name = "Toonily"
    contentWarning = ContentWarning.MIXED
    theme = "madara"
    source {
        lang = "en"
        baseUrl = "https://toonily.com"
    }
}
'''

KOTLIN = '''
abstract class Toonily : MadaraNoAjax(), ConfigurableSource {
    override val mangaSubString = "serie"
    override val chapterMode = ChapterMode.MangaAjax
    override val sendViewCount = false
    override fun chapterListSelector() = "li.wp-manga-chapter"
}
'''


def test_parse_gradle():
    [entry] = _parse_gradle(GRADLE)
    assert entry == {"name": "Toonily", "theme": "madara", "lang": "en",
                     "baseUrl": "https://toonily.com", "nsfw": True}


def test_parse_overrides():
    ov = _parse_overrides(KOTLIN)
    assert ov["mangaSubString"] == "serie"
    assert ov["chapterMode"] == "MangaAjax"
    assert ov["sendViewCount"] is False
    assert ov["chapterListSelector"] == "li.wp-manga-chapter"
    assert ov["baseClass"] == "MadaraNoAjax"


def test_jsoup_contains_translated():
    assert css("div:contains(Status) + div") == 'div:-soup-contains("Status") + div'
    doc = BeautifulSoup("<div>Status</div><div>Ongoing</div>", "lxml")
    assert [e.text for e in select(doc, "div:contains(Status) + div")] == ["Ongoing"]


def test_img_url_prefers_lazy_attrs():
    img = BeautifulSoup('<img src="blank.gif" data-src="/a/1.jpg">', "lxml").img
    assert img_url("https://x.com/ch/1/", img) == "https://x.com/a/1.jpg"


def test_chapter_number():
    assert chapter_number("Chapter 12.5 - The End") == 12.5
    assert chapter_number("Ch. 7") == 7
    assert chapter_number("Epilogue") is None
