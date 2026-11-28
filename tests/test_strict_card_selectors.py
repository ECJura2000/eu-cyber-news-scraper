"""Strict Soup Sieve compatibility without weakening historical source contracts."""
from bs4 import BeautifulSoup

from eu_cyber_news_scraper.parsers import _select_listing_cards


def test_bulgarian_publisher_scope_preserves_first_direct_child():
    selector = 'article.item:has(.newsberg-article-introtext > p:first-child:-soup-contains("Министерството на младежта и спорта"))'
    issuer = "Министерството на младежта и спорта"
    soup = BeautifulSoup(
        f'<article id="correct" class="item"><div class="newsberg-article-introtext"><p>{issuer}</p></div></article>'
        f'<article id="second" class="item"><div class="newsberg-article-introtext"><p>Other</p><p>{issuer}</p></div></article>'
        f'<article id="nested" class="item"><div class="newsberg-article-introtext"><div><p>{issuer}</p></div></div></article>'
        '<article id="community" class="item"><div class="newsberg-article-introtext"><p>Community</p></div></article>',
        "html.parser",
    )
    assert [card["id"] for card in _select_listing_cards(soup, selector)] == ["correct"]


def test_spanish_heading_and_link_must_be_in_same_scope():
    selector = 'li:has(h2.titulo a[href*="/GabinetePrensa/NotasPrensa/"])'
    href = "/GabinetePrensa/NotasPrensa/example"
    soup = BeautifulSoup(
        f'<li id="correct"><h2 class="titulo"><a href="{href}">News</a></h2></li>'
        f'<li id="outside"><h2 class="titulo">Other</h2><a href="{href}">News</a></li>'
        '<li id="wrong-link"><h2 class="titulo"><a href="/elsewhere">Other</a></h2></li>',
        "html.parser",
    )
    assert [card["id"] for card in _select_listing_cards(soup, selector)] == ["correct"]


def test_polish_date_must_be_inside_event_and_preserve_order():
    soup = BeautifulSoup(
        '<li id="first"><div class="event"><span class="date">01.01.2026</span></div></li>'
        '<li id="outside"><div class="event"></div><span class="date">02.01.2026</span></li>'
        '<li id="last"><div class="event"><div><span class="date">03.01.2026</span></div></div></li>',
        "html.parser",
    )
    assert [card["id"] for card in _select_listing_cards(soup, "li:has(.event .date)")] == ["first", "last"]
    assert [card["id"] for card in _select_listing_cards(soup, "li#outside")] == ["outside"]
