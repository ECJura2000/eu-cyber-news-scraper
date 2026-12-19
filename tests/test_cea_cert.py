import asyncio
from datetime import datetime, timezone

import httpx

from eu_cyber_news_scraper.config import load_sources
from eu_cyber_news_scraper.parsers import parse_listing
from eu_cyber_news_scraper.scraper import scrape_source


def test_cea_parent_requires_explicit_institute_and_reports_partial_coverage():
    source = next(s for s in load_sources() if s.id == "fr_cea_list")

    class Client:
        async def get(self, url, **kwargs):
            if url.startswith("https://list.cea.fr/"):
                raise RuntimeError("robots unavailable")
            assert url.startswith("https://www.cea.fr/presse/Pages/actualites-communiques/")
            if "toutes-les-" in url:
                html = "".join(
                    f'<div class="intro"><small class="date">12 octobre 2026</small>'
                    f'<strong class="title"><a href="/presse/Pages/actualites-communiques/ntic/{key}.aspx">'
                    f'Actualités numériques {key}</a></strong><p>{summary}</p></div>'
                    for key, summary in [("list", "Institut CEA-List"), ("cyber", "Sécurité"), ("other", "CEA-Leti")]
                )
            else:
                name = "CEA-List" if "cyber.aspx" in url else "CEA-Leti"
                html = f'<div id="content"><div class="ms-rtestate-field">{name}</div></div>'
            return httpx.Response(200, text=html, request=httpx.Request("GET", url))

    result = asyncio.run(scrape_source(
        source, Client(), since=datetime(2026, 10, 1, tzinfo=timezone.utc),
        until=datetime(2026, 11, 1, tzinfo=timezone.utc), include_unmatched=True,
        observed_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
    ))
    assert {item.url.split("/")[-1] for item in result.articles} == {"list.aspx", "cyber.aspx"}
    assert "可能不完整" in result.status.warning


def test_cert_only_dated_publication_cards_not_year_navigation():
    source = next(s for s in load_sources() if s.id == "eu_cert_threat")
    items = parse_listing("""
        <a href="/publications/threat-intelligence/2025">2025</a>
        <li class="publications--list--item">
        <a class="publications--list--item--link" href="/publications/threat-intelligence/cb26-12/">
        <h3>Cyber Brief 26-12 - November 2026</h3>
        <div class="publications--list--item--link--date">Tuesday, December 01, 2026 03:10:00 PM CET</div>
        </a></li>""", source, source.listing_url)
    assert len(items) == 1
    assert items[0].published_date_local == "2026-12-01"
