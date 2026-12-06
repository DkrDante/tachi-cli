from bs4 import BeautifulSoup

from tachi import sources
from tachi.sources.webtoons import Webtoons, number_episodes

LISTING = """
<ul class="webtoon_list">
  <li><a href="https://www.webtoons.com/en/fantasy/tower-of-god/list?title_no=95">
      <img src="https://webtoon-phinf.pstatic.net/tog.jpg"><strong class="title">Tower of God</strong></a></li>
  <li><a href="/en/canvas/meme-girls/list?title_no=304446"><img src="https://x/mg.jpg"><p class="subj">Meme Girls</p></a></li>
  <li><a href="https://www.webtoons.com/en/promo"><span class="title">Not a series</span></a></li>
</ul>"""


def test_registered_and_owns_its_links():
    src = sources.get("webtoons")
    assert isinstance(src, Webtoons)
    assert sources.for_url("https://www.webtoons.com/en/fantasy/tower-of-god/list?title_no=95") is src


def test_cards_skip_links_without_a_series_number():
    cards = Webtoons()._cards(BeautifulSoup(LISTING, "lxml"))
    assert [(m.title, m.cover) for m in cards] == [("Tower of God", "https://webtoon-phinf.pstatic.net/tog.jpg"),
                                                   ("Meme Girls", "https://x/mg.jpg")]
    assert cards[1].url == "https://www.webtoons.com/en/canvas/meme-girls/list?title_no=304446"


def test_title_number_and_type():
    w = Webtoons()
    assert w._title_no("https://www.webtoons.com/en/fantasy/tower-of-god/list?title_no=95") == ("95", "webtoon")
    assert w._title_no("https://www.webtoons.com/en/canvas/meme-girls/list?title_no=304446") == ("304446", "canvas")
    assert w._title_no("https://www.webtoons.com/challenge/episodeList?titleNo=7") == ("7", "canvas")


def test_numbers_follow_titles_and_carry_across_seasons():
    titles = ["Ep. 1", "Ep. 2", "Bonus Ep. 2: Behind the scenes", "Season 2 Ep. 1", "Season 2 Ep. 2"]
    assert number_episodes(titles) == [1.0, 2.0, 2.01, 3.0, 4.0]


def test_falls_back_to_sequential_numbers():
    assert number_episodes(["Prologue", "The fall", "Ep. 3", "Ashes"]) == [1.0, 2.0, 3.0, 4.0]
