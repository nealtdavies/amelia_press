from datetime import datetime, timedelta, timezone

import pytest
from conftest import FakeFetcher, rss

from pressdigest.browser import Page
from pressdigest.config import SourceConfig
from pressdigest.discovery import (
    DiscoveryError,
    clean_text,
    discover,
    find_feed_links,
    is_allowed,
    parse_feed,
    parse_listing,
)

NOW = datetime(2026, 11, 4, 6, 30, tzinfo=timezone.utc)


def _source(**kw) -> SourceConfig:
    base = {"key": "variety", "name": "Variety", "homepage": "https://variety.com/",
            "discovery": "feed", "feed_url": "https://variety.com/feed/",
            "allowed_domains": ["variety.com"]}
    base.update(kw)
    return SourceConfig.model_validate(base)


def test_parse_feed_filters_foreign_and_old_items() -> None:
    body = rss([("Good", "https://variety.com/2026/tv/good/"),
                ("Foreign", "https://evil.example/x"),
                ("Sub", "https://news.variety.com/y#frag")])
    old = rss([("Old", "https://variety.com/old/")], pub_date="Mon, 01 Jan 2024 00:00:00 GMT")
    items = parse_feed(body, _source(), max_age=timedelta(hours=48), now=NOW)
    assert [i.url for i in items] == ["https://variety.com/2026/tv/good/", "https://news.variety.com/y"]
    assert items[0].summary == "Teaser for Good"
    assert parse_feed(old, _source(), max_age=timedelta(hours=48), now=NOW) == []


def test_parse_feed_rejects_garbage() -> None:
    with pytest.raises(DiscoveryError):
        parse_feed("<<<not xml", _source(), max_age=timedelta(hours=48), now=NOW)


def test_is_allowed() -> None:
    assert is_allowed("https://variety.com/a", ["variety.com"])
    assert is_allowed("https://www.variety.com/a", ["variety.com"])
    assert not is_allowed("https://notvariety.com/a", ["variety.com"])
    assert not is_allowed("javascript:alert(1)", ["variety.com"])
    assert not is_allowed("file:///etc/passwd", ["variety.com"])
    assert not is_allowed("http://localhost/admin", ["variety.com"])


def test_parse_listing_uses_pattern_and_dedupes() -> None:
    src = _source(discovery="page", feed_url=None, listing_url="https://variety.com/latest",
                  link_pattern=r"/\d{4}/")
    html = ('<a href="/2026/tv/one/">One</a> <a href="/2026/tv/one/">One again</a>'
            '<a href="/about">About</a> <a href="https://other.com/2026/x">Other</a>'
            '<a href="/2026/film/two/"><span>Two</span></a>')
    items = parse_listing(html, "https://variety.com/latest", src)
    assert [(i.url, i.title) for i in items] == [
        ("https://variety.com/2026/tv/one/", "One"),
        ("https://variety.com/2026/film/two/", "Two"),
    ]


def test_find_feed_links() -> None:
    html = ('<head><link rel="alternate" type="application/rss+xml" href="/feed/">'
            '<link type="application/atom+xml" rel="alternate" href="https://x.com/atom">'
            '<link rel="stylesheet" href="/s.css"></head>')
    assert find_feed_links(html, "https://x.com/") == ["https://x.com/feed/", "https://x.com/atom"]


def test_auto_discovery_uses_advertised_feed() -> None:
    src = _source(discovery="auto", feed_url=None)
    fetcher = FakeFetcher({
        "https://variety.com/": Page("https://variety.com/", 200,
                                     '<link rel="alternate" type="application/rss+xml" href="/rss">'),
        "https://variety.com/rss": Page("https://variety.com/rss", 200,
                                        rss([("A", "https://variety.com/a/")],
                                            pub_date=datetime.now(timezone.utc).strftime(
                                                "%a, %d %b %Y %H:%M:%S GMT"))),
    })
    items = discover(src, fetcher, max_age=timedelta(hours=48))
    assert [i.url for i in items] == ["https://variety.com/a/"]


def test_auto_discovery_without_feed_errors() -> None:
    src = _source(discovery="auto", feed_url=None)
    fetcher = FakeFetcher({"https://variety.com/": Page("https://variety.com/", 200, "<html></html>")})
    with pytest.raises(DiscoveryError):
        discover(src, fetcher, max_age=timedelta(hours=48))


def test_clean_text() -> None:
    assert clean_text("<p>Hello&nbsp;<b>world</b></p>") == "Hello world"
    assert clean_text(None) is None
    assert clean_text("word " * 500, limit=20).endswith("…")
