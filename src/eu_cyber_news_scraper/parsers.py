from __future__ import annotations

import html as html_module
import json
import re
from datetime import datetime, timezone
from typing import Any, Iterable, Iterator
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit
from zoneinfo import ZoneInfo

import dateparser
import feedparser
from bs4 import BeautifulSoup
from bs4.element import Tag

from .adapter_registry import PARSER_ADAPTERS

# Retain the existing module-level imports for callers of this module.
from .ministry_adapters import MINISTRY_FEED_ADAPTERS as MINISTRY_FEED_ADAPTERS
from .ministry_adapters import MINISTRY_LISTING_ADAPTERS as MINISTRY_LISTING_ADAPTERS
from .ministry_adapters import parse_ministry_feed as parse_ministry_feed
from .ministry_adapters import parse_ministry_listing as parse_ministry_listing
from .models import Article, DateCandidate, Source, has_credible_date_conflict
from .north_adapters import NORTH_ADAPTERS as NORTH_ADAPTERS
from .north_adapters import parse_north_feed as parse_north_feed
from .north_adapters import parse_north_listing as parse_north_listing
from .round4_north_adapters import ROUND4_NORTH_ADAPTERS as ROUND4_NORTH_ADAPTERS
from .round4_north_adapters import parse_round4_listing as parse_round4_listing
from .round4_south_adapters import ROUND4_SOUTH_FEED_ADAPTERS as ROUND4_SOUTH_FEED_ADAPTERS
from .round4_south_adapters import parse_round4_south_feed as parse_round4_south_feed

DATE_SETTINGS = {
    "RETURN_AS_TIMEZONE_AWARE": True,
    "TIMEZONE": "UTC",
    "TO_TIMEZONE": "UTC",
    # Every configured authority is European; numeric dates such as
    # 08-04-2026 therefore mean 8 April, not August 4.
    "DATE_ORDER": "DMY",
    "PREFER_DAY_OF_MONTH": "first",
}

DATE_SOURCE_PRIORITY = {
    "feed-published": 100,
    "json-api": 100,
    "json-ld": 90,
    "article-meta": 80,
    "time-element": 70,
    "source-selector": 60,
    "visible-text": 40,
    "title-text": 20,
}

NAVIGATION_TITLES = {
    "next",
    "next page",
    "previous",
    "previous page",
    "nächste seite",
    "vorherige seite",
    "weiter",
    "zurück",
    "page suivante",
    "page précédente",
    "wissenschaft",
    "navigation und service",
}


def parse_datetime(
    value: str | None,
    languages: Iterable[str] = (),
    timezone_name: str = "UTC",
    *,
    date_order: str = "DMY",
    date_formats: Iterable[str] = (),
) -> datetime | None:
    if not value:
        return None
    languages = tuple(languages)
    normalized = value.strip()
    exact_dates: set[datetime] = set()
    for date_format in date_formats:
        try:
            exact = datetime.strptime(normalized, date_format)
            if exact.tzinfo is None:
                exact = exact.replace(tzinfo=ZoneInfo(timezone_name))
            exact_dates.add(exact.astimezone(timezone.utc))
        except ValueError:
            continue
    if len(exact_dates) > 1:
        return None
    if exact_dates:
        return next(iter(exact_dates))
    if re.fullmatch(r"\d{8}T\d{6}Z", normalized):
        try:
            return datetime.strptime(normalized, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    hungarian = re.fullmatch(r"(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.", normalized)
    if "hu" in languages and hungarian:
        try:
            year, month, day = (int(part) for part in hungarian.groups())
            return datetime(
                year, month, day, tzinfo=ZoneInfo(timezone_name),
            ).astimezone(timezone.utc)
        except ValueError:
            return None
    latvian = re.match(r"^(\d{4})\.\s*gada\s+(\d{1,2})\.\s*(.+)$", normalized, flags=re.IGNORECASE)
    if latvian:
        normalized = f"{latvian.group(2)}. {latvian.group(3)} {latvian.group(1)}"
    normalized = re.sub(r"\s+d\.\s*$", "", normalized, flags=re.IGNORECASE)
    for locative, nominative in {"janvārī": "janvāris", "februārī": "februāris", "martā": "marts", "aprīlī": "aprīlis", "maijā": "maijs", "jūnijā": "jūnijs", "jūlijā": "jūlijs", "augustā": "augusts", "septembrī": "septembris", "oktobrī": "oktobris", "novembrī": "novembris", "decembrī": "decembris"}.items():
        normalized = re.sub(rf"\b{locative}\b", nominative, normalized, flags=re.IGNORECASE)
    normalized = re.sub(
        r"^(?:Publié le|Veröffentlicht am|Pressemitteilung vom|Release Date:|"
        r"Publicerades:?|Publiceret:?|Dato:)\s+",
        "",
        normalized,
        flags=re.IGNORECASE,
    )
    normalized = re.sub(
        r"^(?:lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche|"
        r"montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag)\s+",
        "",
        normalized,
        flags=re.IGNORECASE,
    )
    if re.match(r"^\d{4}-\d{2}-\d{2}(?:[T ]|$)", normalized):
        try:
            parsed = datetime.fromisoformat(normalized.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=ZoneInfo(timezone_name))
            return parsed.astimezone(timezone.utc)
        except ValueError:
            pass
    settings = {**DATE_SETTINGS, "TIMEZONE": timezone_name, "DATE_ORDER": date_order,
                "PREFER_LOCALE_DATE_ORDER": False, "STRICT_PARSING": True}
    parsed_value = dateparser.parse(normalized, languages=list(languages) or None, settings=settings)
    if not isinstance(parsed_value, datetime):
        return None
    parsed = parsed_value
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo(timezone_name))
    return parsed.astimezone(timezone.utc)


def apply_publication_date(
    article: Article,
    raw_value: str | None,
    *,
    timezone_name: str,
    languages: Iterable[str],
    source: str,
    confidence: str,
    date_order: str = "DMY",
    date_formats: Iterable[str] = (),
) -> bool:
    raw = str(raw_value or "").strip()
    parsed = parse_datetime(raw, languages, timezone_name, date_order=date_order, date_formats=date_formats)
    if not parsed:
        if raw and article.published_at is None:
            article.published_at_raw = raw
            article.date_source = source
            article.date_confidence = "low"
        return False
    precision = "datetime" if re.search(r"\d{1,2}:\d{2}|T\d{2}", raw) else "date"
    local_date = parsed.astimezone(ZoneInfo(timezone_name)).date().isoformat()
    candidate = DateCandidate(
        raw_value=raw,
        parsed_at_utc=parsed.isoformat(),
        local_date=local_date,
        timezone=timezone_name,
        precision=precision,
        source=source,
        confidence=confidence,
    )
    article.date_candidates.append(candidate)
    article.date_conflict = has_credible_date_conflict(article.date_candidates)
    current_priority = DATE_SOURCE_PRIORITY.get(article.date_source, -1)
    candidate_priority = DATE_SOURCE_PRIORITY.get(source, 0)
    if article.published_at and current_priority > candidate_priority:
        return False
    for item in article.date_candidates:
        item.selected = False
    candidate.selected = True
    article.published_at = parsed
    article.published_at_raw = raw
    article.published_timezone = timezone_name
    article.published_date_local = local_date
    article.date_precision = precision
    article.date_source = source
    article.date_confidence = confidence
    return True


def plain_text(value: str | None) -> str:
    if not value:
        return ""
    return " ".join(BeautifulSoup(html_module.unescape(value), "html.parser").stripped_strings)


def discover_feeds(html: str, base_url: str) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    urls: list[str] = []
    for link in soup.select("link[rel~='alternate'][href]"):
        media_type = _attribute(link, "type").casefold()
        if "rss" in media_type or "atom" in media_type or "xml" in media_type:
            urls.append(urljoin(base_url, _attribute(link, "href")))
    return list(dict.fromkeys(urls))


def parse_feed(payload: bytes | str, source: Source, fetched_from: str) -> list[Article]:
    adapter = PARSER_ADAPTERS.feed(source.parser_adapter)
    if adapter is not None:
        return adapter(payload, source, fetched_from)
    if _looks_like_json(payload):
        if source.parser_adapter == "wordpress_rest":
            return _parse_wordpress_json(payload, source, fetched_from)
        return _parse_presscorner_json(payload, source, fetched_from)
    feed = feedparser.parse(payload)
    if feed.bozo and not feed.entries:
        raise ValueError(f"Invalid feed: {feed.get('bozo_exception', 'unknown parse error')}")
    articles = []
    for entry in feed.entries:
        title = plain_text(entry.get("title"))
        url = entry.get("link") or ""
        if not title or not url or not allowed_article_url(source, url):
            continue
        raw_date = entry.get("published") or entry.get("updated") or entry.get("created")
        content = entry.get("content") or [{}]
        article = Article(
                source_id=source.id,
                country=source.country,
                source_name=source.name_zh,
                institution_type=source.institution_type,
                language=source.language,
                title=title,
                url=url,
                summary=plain_text(entry.get("summary") or entry.get("description") or content[0].get("value")),
                fetched_via=f"feed:{fetched_from}",
                published_timezone=source.timezone,
            )
        apply_publication_date(
            article,
            raw_date,
            timezone_name=source.timezone, date_order=source.date_order, date_formats=source.date_formats,
            languages=tuple(dict.fromkeys(("en", *_date_languages(source.language)))),
            source="feed-published",
            confidence="high",
        )
        articles.append(article)
    return articles


def _parse_sitecore_public(payload: str, source: Source) -> list[Article]:
    from .sitecore_public import NEWS_TEMPLATE, guid

    data = json.loads(payload)
    if data.get("source_url") != source.listing_url or not data.get("scope"):
        raise ValueError("Public content lacks this ministry's listing scope")
    scope = {guid(value) for value in data["scope"]}
    articles = []
    for row in data["articles"]:
        if guid(row.get("template") or "00000000-0000-0000-0000-000000000000") != NEWS_TEMPLATE:
            continue
        if not scope.intersection(guid(value) for value in row.get("areas", [])):
            continue
        url = urljoin(source.listing_url, row["path"])
        if urlsplit(url).hostname != urlsplit(source.listing_url).hostname or not allowed_article_url(source, url):
            continue
        title = plain_text(row.get("title"))
        if not title:
            continue
        article = Article(source_id=source.id, country=source.country, source_name=source.name_zh,
                          title=title, url=url, language=source.language,
                          institution_type=source.institution_type, published_timezone=source.timezone,
                          summary=plain_text(row.get("summary")), fetched_via=f"public-sitecore:{source.listing_url}")
        if str(row.get("date") or "").startswith("00010101"):
            raise ValueError("Official public news item has no valid publication date")
        if not apply_publication_date(article, row.get("date"), timezone_name=source.timezone, date_order=source.date_order, date_formats=source.date_formats,
                                      languages=(source.language,), source="json-api", confidence="high"):
            raise ValueError("Official public news item has no valid publication date")
        articles.append(article)
    return articles


# Preserve the exact historical source contracts and evidence records. Soup Sieve
# 4 rejects complex relative selectors inside :has(); evaluate these three
# known predicates in two strict, ordinary selector steps instead. Do not
# disable strict parsing or broaden a card's publisher/date/link requirements.
_COMPLEX_CARD_SELECTORS: dict[str, tuple[str, str]] = {
    'article.item:has(.newsberg-article-introtext > p:first-child:-soup-contains("Министерството на младежта и спорта"))': (
        "article.item",
        '.newsberg-article-introtext > p:first-child:-soup-contains("Министерството на младежта и спорта")',
    ),
    'li:has(h2.titulo a[href*="/GabinetePrensa/NotasPrensa/"])': (
        "li",
        'h2.titulo a[href*="/GabinetePrensa/NotasPrensa/"]',
    ),
    "li:has(.event .date)": ("li", ".event .date"),
}


def _select_listing_cards(soup: BeautifulSoup, selector: str) -> list[Tag]:
    predicate = _COMPLEX_CARD_SELECTORS.get(selector)
    if predicate is None:
        return list(soup.select(selector))
    outer, inner = predicate
    return [card for card in soup.select(outer) if card.select_one(inner) is not None]


def parse_listing(html: str, source: Source, base_url: str) -> list[Article]:
    adapter = PARSER_ADAPTERS.listing(source.parser_adapter)
    if adapter is not None:
        return adapter(html, source, base_url)
    soup = BeautifulSoup(html, "lxml")
    base_node = soup.select_one("base[href]")
    document_base = urljoin(base_url, _attribute(base_node, "href")) if base_node else base_url
    if source.card_selectors:
        candidates = [node for selector in source.card_selectors for node in _select_listing_cards(soup, selector)]
    else:
        # Prefer semantic content containers. Falling back to anchors inside
        # main avoids treating site-wide headers and footers as news.
        candidates = [
            node
            for node in soup.select(
                "article, [class*='news-item' i], [class*='teaser' i], [class*='card' i], main li"
            )
            if not node.find_parent(("header", "footer", "nav"))
        ]
        if not candidates:
            candidates = [
                node
                for node in soup.select("main a[href], body a[href]")
                if not node.find_parent(("header", "footer", "nav"))
            ]
    articles = []
    seen_urls: set[str] = set()
    for candidate in candidates:
        if candidate.name == "a":
            links = [candidate]
        elif source.link_selectors:
            links = [node for selector in source.link_selectors for node in candidate.select(selector)]
        else:
            links = candidate.select("a[href]")
        link = next(
            (
                node
                for node in links
                if _attribute(node, "href")
                and allowed_article_url(source, urljoin(document_base, _attribute(node, "href").strip()))
            ),
            None,
        )
        if link is None:
            continue
        url = urljoin(document_base, _attribute(link, "href").strip())
        canonical = _canonical_candidate_url(url)
        if canonical in seen_urls:
            continue
        link_text = plain_text(link.get_text(" "))
        context = candidate if source.card_selectors and candidate.name == "a" else (
            _candidate_context(link) if candidate.name == "a" else candidate
        )
        title_node = None
        if source.title_selectors:
            title_node = next(
                (context.select_one(selector) for selector in source.title_selectors if context.select_one(selector)),
                None,
            )
        elif len(link_text) < 8:
            title_node = context.select_one("h1, h2, h3, h4")
        title = plain_text(title_node.get_text(" ") if title_node else link.get_text(" "))
        if source.parser_adapter == "dpma_press_release" and context.name == "h3":
            # The date is the link text. The headline follows in a separate list.
            sibling = context.find_next_sibling()
            if sibling and sibling.name == "ul" and (headline := sibling.find("li")):
                title = plain_text(headline.get_text(" ")) or title
        if len(title) < 8 or _looks_like_navigation_title(title):
            continue
        time_node = context.select_one("time")
        date_text = ""
        date_source = "visible-text"
        date_confidence = "low"
        if source.date_selectors:
            date_node = next(
                (context.select_one(selector) for selector in source.date_selectors if context.select_one(selector)),
                None,
            )
            if date_node:
                raw_date_text = _attribute(date_node, "datetime") or date_node.get_text(" ")
                date_text = _extract_date_text(raw_date_text) or raw_date_text
                date_source = "source-selector"
                date_confidence = "high"
        if time_node:
            date_text = date_text or _attribute(time_node, "datetime") or time_node.get_text(" ")
            if date_source == "visible-text":
                date_source = "time-element"
                date_confidence = "high"
        if not date_text:
            date_text = _extract_date_text(context.get_text(" "))
        if source.summary_selectors:
            summary_node = next(
                (context.select_one(selector) for selector in source.summary_selectors if context.select_one(selector)),
                None,
            )
        else:
            summary_node = context.select_one("p")
        seen_urls.add(canonical)
        article = Article(
                source_id=source.id,
                country=source.country,
                source_name=source.name_zh,
                institution_type=source.institution_type,
                language=source.language,
                title=title,
                url=url,
                summary=plain_text(summary_node.get_text(" ") if summary_node else ""),
                fetched_via=f"html:{base_url}",
                published_timezone=source.timezone,
            )
        apply_publication_date(
            article,
            date_text,
            timezone_name=source.timezone, date_order=source.date_order, date_formats=source.date_formats,
            languages=_date_languages(source.language),
            source=date_source,
            confidence=date_confidence,
        )
        articles.append(article)
    return articles


def _looks_like_json(payload: bytes | str) -> bool:
    prefix = payload[:100].decode("utf-8", errors="ignore") if isinstance(payload, bytes) else payload[:100]
    return prefix.lstrip().startswith(("{", "["))


def _parse_wordpress_json(payload: bytes | str, source: Source, fetched_from: str) -> list[Article]:
    try:
        data = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError) as exc:
        raise ValueError(f"Invalid WordPress JSON feed: {exc}") from exc
    if not isinstance(data, list):
        raise ValueError("Invalid WordPress JSON feed: expected a list of posts")
    articles = []
    for row in data:
        if not isinstance(row, dict):
            continue
        title_data = row.get("title")
        title = plain_text(title_data.get("rendered") if isinstance(title_data, dict) else str(title_data or ""))
        url = str(row.get("link") or "")
        if not title or not url or not allowed_article_url(source, url):
            continue
        excerpt_data = row.get("excerpt")
        summary = plain_text(
            excerpt_data.get("rendered") if isinstance(excerpt_data, dict) else str(excerpt_data or "")
        )
        article = Article(
            source_id=source.id,
            country=source.country,
            source_name=source.name_zh,
            institution_type=source.institution_type,
            language=source.language,
            title=title,
            url=url,
            summary=summary,
            fetched_via=f"json:{fetched_from}",
            published_timezone=source.timezone,
        )
        date_gmt = str(row.get("date_gmt") or "")
        apply_publication_date(
            article,
            f"{date_gmt}Z" if date_gmt else str(row.get("date") or ""),
            timezone_name=source.timezone, date_order=source.date_order, date_formats=source.date_formats,
            languages=_date_languages(source.language),
            source="json-api",
            confidence="high",
        )
        articles.append(article)
    return articles


def _parse_presscorner_json(payload: bytes | str, source: Source, fetched_from: str) -> list[Article]:
    try:
        data = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError) as exc:
        raise ValueError(f"Invalid JSON feed: {exc}") from exc
    rows = data.get("docuLanguageListResources", []) if isinstance(data, dict) else []
    articles = []
    for row in rows:
        title = plain_text(row.get("title"))
        reference = str(row.get("refCode") or "")
        if not title or not reference:
            continue
        slug = reference.casefold().replace("/", "_")
        url = f"https://ec.europa.eu/commission/presscorner/detail/en/{slug}"
        if not allowed_article_url(source, url):
            continue
        article = Article(
                source_id=source.id,
                country=source.country,
                source_name=source.name_zh,
                institution_type=source.institution_type,
                language=source.language,
                title=title,
                url=url,
                summary=plain_text(row.get("leadText")),
                fetched_via=f"json:{fetched_from}",
                published_timezone=source.timezone,
            )
        apply_publication_date(
            article,
            row.get("eventDate"),
            timezone_name=source.timezone, date_order=source.date_order, date_formats=source.date_formats,
            languages=_date_languages(source.language),
            source="json-api",
            confidence="high",
        )
        articles.append(article)
    return articles


def enrich_from_detail(article: Article, html: str, source: Source | None = None) -> Article:
    soup = BeautifulSoup(html, "lxml")
    structured = _article_json_ld(soup)
    title = _first(
        structured.get("headline"),
        _heading_value(soup),
        _meta(soup, "property", "og:title"),
        _meta(soup, "name", "twitter:title"),
        soup.title.string if soup.title else "",
    )
    summary = _first(
        structured.get("description"),
        _meta(soup, "property", "og:description"),
        _meta(soup, "name", "description"),
    )
    normalized_title = plain_text(title)
    if title and len(normalized_title) >= 8 and not _looks_like_navigation_title(normalized_title):
        article.title = normalized_title
    if summary and len(plain_text(summary)) > len(article.summary):
        article.summary = plain_text(summary)
    adapter_date = _adapter_date_value(soup, source)
    source_date = _source_date_value(soup, source)
    generic_date_meta = "" if source and source.parser_adapter == "dpma_press_release" else _meta(soup, "name", "date")
    date_candidates = (
        ("json-ld", "high", structured.get("datePublished")),
        ("article-meta", "high", _meta(soup, "property", "article:published_time")),
        ("article-meta", "high", generic_date_meta),
        ("time-element", "high", _time_value(soup)),
        ("source-selector", "high", adapter_date or source_date),
        ("visible-text", "medium", _visible_date_value(soup)),
        ("title-text", "low", _title_date_value(soup)),
    )
    for date_source, confidence, date_value in date_candidates:
        apply_publication_date(
            article,
            str(date_value or ""),
            timezone_name=source.timezone if source else (article.published_timezone or "UTC"),
            date_order=source.date_order if source else "DMY",
            date_formats=source.date_formats if source else (),
            languages=_date_languages(article.language),
            source=date_source,
            confidence=confidence,
        )
    return article


def _adapter_date_value(soup: BeautifulSoup, source: Source | None) -> str:
    if not source or source.parser_adapter != "dpma_press_release":
        return ""
    match = re.search(
        r"Pressemitteilung\s+vom\s+\d{1,2}\.?\s+[A-Za-zÀ-ÿäöüÄÖÜß]+\s+\d{4}",
        soup.get_text(" ", strip=True),
        flags=re.IGNORECASE,
    )
    return match.group(0) if match else ""


def _source_date_value(soup: BeautifulSoup, source: Source | None) -> str:
    if not source:
        return ""
    for selector in source.date_selectors:
        node = soup.select_one(selector)
        if node:
            return _attribute(node, "datetime") or node.get_text(" ", strip=True)
    return ""


def allowed_article_url(source: Source, url: str) -> bool:
    parts = urlsplit(url)
    domain = parts.netloc.casefold().split(":")[0]
    if parts.scheme not in {"http", "https"}:
        return False
    if source.allow_domains and not any(domain == allowed or domain.endswith(f".{allowed}") for allowed in source.allow_domains):
        return False
    target = f"{parts.path}?{parts.query}" if parts.query else parts.path
    if source.include_patterns and not any(re.search(pattern, target, flags=re.IGNORECASE) for pattern in source.include_patterns):
        return False
    if any(re.search(pattern, target, flags=re.IGNORECASE) for pattern in source.exclude_patterns):
        return False
    return True


def _date_languages(language: str) -> tuple[str, ...]:
    language = language.split('-')[0]
    return ("nb",) if language == "no" else ((language,) if language in {"en", "fr", "de", "es", "pt", "it", "pl", "da", "sv", "et", "lv", "lt", "nl", "ro", "fi", "bg", "hr", "el", "cs", "hu", "lb", "mt", "sk", "sl"} else ())


def _candidate_context(link: Tag) -> Tag:
    context = link
    for parent in link.parents:
        if getattr(parent, "name", None) in {"article", "li"}:
            return parent
        classes = _attribute(parent, "class").casefold() if isinstance(parent, Tag) else ""
        if getattr(parent, "name", None) not in {"h1", "h2", "h3", "h4"} and re.search(
            r"(?:^|[-_\s])(card|item|news|teaser|result)(?:$|[-_\s])", classes
        ):
            return parent
        if getattr(parent, "name", None) in {"main", "body"}:
            break
    return context


def _looks_like_navigation_title(value: str) -> bool:
    normalized = plain_text(value).casefold().strip(" .:›»←→")
    if normalized in NAVIGATION_TITLES:
        return True
    return bool(re.fullmatch(r"(?:page|seite)\s+\d+", normalized))


def _extract_date_text(value: str) -> str:
    patterns = (
        r"\b\d{1,2}[./-]\d{1,2}[./-]\d{4}\b",
        r"\b\d{4}-\d{2}-\d{2}\b",
        r"\b\d{1,2}\.?\s+[^\W\d_]+\s+\d{4}\b",
        r"\b\d{4}\s+m\.\s+[^\W\d_]+\s+\d{1,2}(?:\s+d\.)?",
        r"\b\d{4}\.\s+gada\s+\d{1,2}\.\s+[^\W\d_]+",
        r"\b\d{1,2}(?:st|nd|rd|th)\s+[A-Za-z]+\s+\d{4}\b",
        r"\b(?:Publié le|Veröffentlicht am|Release Date:)\s+[^|]{6,40}",
    )
    for pattern in patterns:
        match = re.search(pattern, value, flags=re.IGNORECASE)
        if match:
            return match.group(0)
    return ""


def _article_json_ld(soup: BeautifulSoup) -> dict[str, Any]:
    for node in soup.select("script[type='application/ld+json']"):
        try:
            payload = json.loads(node.string or "{}")
        except (json.JSONDecodeError, TypeError):
            continue
        for item in _walk_json_ld(payload):
            type_value = item.get("@type", "")
            types = type_value if isinstance(type_value, list) else [type_value]
            if any(value in {"Article", "NewsArticle", "Report", "TechArticle", "BlogPosting"} for value in types):
                return item
    return {}


def _walk_json_ld(payload: Any) -> Iterator[dict[str, Any]]:
    if isinstance(payload, list):
        for item in payload:
            yield from _walk_json_ld(item)
    elif isinstance(payload, dict):
        yield payload
        if "@graph" in payload:
            yield from _walk_json_ld(payload["@graph"])


def _meta(soup: BeautifulSoup, attr: str, value: str) -> str:
    node = soup.find("meta", attrs={attr: value})
    return _attribute(node, "content") if isinstance(node, Tag) else ""


def _time_value(soup: BeautifulSoup) -> str:
    node = soup.select_one("time[datetime], time")
    if not node:
        return ""
    return _attribute(node, "datetime") or node.get_text(" ")


def _visible_date_value(soup: BeautifulSoup) -> str:
    node = soup.select_one(
        "[class*='publish' i], [class*='date' i], [id*='publish' i], [id*='date' i]"
    )
    if node:
        text = node.get_text(" ", strip=True)
        return _extract_date_text(text) or text
    # Some authorities publish an explicitly labelled date without a date
    # class or <time> element. Restrict the fallback to article content and
    # publication labels so event dates in the body are not mistaken for it.
    content = soup.select_one("main, article")
    if content:
        match = re.search(
            r"\b(?:Publicerades|Publiceret|Dato)\s*:?\s*"
            r"(\d{4}-\d{2}-\d{2}|\d{1,2}[./-]\d{1,2}[./-]\d{4})\b",
            content.get_text(" ", strip=True),
            flags=re.IGNORECASE,
        )
        if match:
            return match.group(0)
    return ""


def _title_date_value(soup: BeautifulSoup) -> str:
    return _extract_date_text(soup.title.get_text(" ", strip=True)) if soup.title else ""


def _heading_value(soup: BeautifulSoup) -> str:
    node = soup.select_one("main h1, article h1, h1")
    return node.get_text(" ", strip=True) if node else ""


def _first(*values: object) -> str:
    return next((str(value) for value in values if value), "")


def _attribute(node: Tag, name: str) -> str:
    value = node.get(name, "")
    if isinstance(value, list):
        return " ".join(str(item) for item in value)
    return str(value or "")


def _canonical_candidate_url(value: str) -> str:
    parts = urlsplit(value)
    path = re.sub(r"/{2,}", "/", parts.path).rstrip("/") or "/"
    query = urlencode(
        sorted(
            (key, item)
            for key, item in parse_qsl(parts.query, keep_blank_values=True)
            if not key.casefold().startswith("utm_")
        )
    )
    suffix = f"?{query}" if query else ""
    return f"{parts.scheme.casefold()}://{parts.netloc.casefold()}{path}{suffix}"
