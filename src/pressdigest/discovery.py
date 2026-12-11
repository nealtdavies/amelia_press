"""Finding each publication's latest stories (feeds or a listing page)."""

from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urldefrag, urljoin, urlsplit

import feedparser

from .browser import Fetcher
from .config import SourceConfig

log = logging.getLogger(__name__)

_TAG_RE = re.compile(r"<[^>]+>")
_HREF_RE = re.compile(r"""<a\b[^>]*?\bhref\s*=\s*["']([^"'#]+)["'][^>]*>(.*?)</a>""",
                      re.IGNORECASE | re.DOTALL)
_FEED_LINK_RE = re.compile(
    r"""<link\b[^>]*\btype\s*=\s*["']application/(?:rss|atom)\+xml["'][^>]*>""", re.IGNORECASE)
_HREF_ATTR_RE = re.compile(r"""\bhref\s*=\s*["']([^"']+)["']""", re.IGNORECASE)


@dataclass(frozen=True)
class Candidate:
    url: str
    title: str
    summary: str | None
    published_at: datetime | None


class DiscoveryError(Exception):
    """The source's feed or listing page could not be read."""


def clean_text(value: str | None, limit: int = 600) -> str | None:
    if not value:
        return None
    text = html.unescape(_TAG_RE.sub(" ", value))
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: limit - 1].rsplit(" ", 1)[0] + "…"
    return text or None


def is_allowed(url: str, allowed_domains: list[str]) -> bool:
    """Only http(s) links on the publication's own domains are followed."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    host = parts.hostname.lower()
    return any(host == d or host.endswith("." + d) for d in allowed_domains)


def normalise_url(url: str) -> str:
    return urldefrag(url.strip())[0]


def parse_feed(body: str, source: SourceConfig, *, max_age: timedelta,
               now: datetime | None = None) -> list[Candidate]:
    """Parse an RSS or Atom document into recent, allowed article candidates."""
    now = now or datetime.now(timezone.utc)
    parsed = feedparser.parse(body)
    if parsed.bozo and not parsed.entries:
        raise DiscoveryError(f"feed could not be parsed: {parsed.bozo_exception}")
    found: list[Candidate] = []
    for entry in parsed.entries:
        link = entry.get("link")
        title = clean_text(entry.get("title"), 300)
        if not link or not title:
            continue
        link = normalise_url(link)
        if not is_allowed(link, source.allowed_domains):
            continue
        published = None
        stamp = entry.get("published_parsed") or entry.get("updated_parsed")
        if stamp:
            published = datetime(*stamp[:6], tzinfo=timezone.utc)
            if now - published > max_age:
                continue
        found.append(Candidate(link, title, clean_text(entry.get("summary")), published))
    return found


_DATE_ONLY_RE = re.compile(r"^[\d\s./\-:,]+$|^\w{3,9}\s+\d{1,2}(,\s*\d{4})?$")


def looks_like_date(text: str) -> bool:
    """True for link text that is only a date or number (e.g. '05.11.26'), not a headline."""
    return bool(_DATE_ONLY_RE.match(text.strip()))


def title_from_url(url: str) -> str:
    """A readable fallback headline from the last part of the address."""
    slug = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    return re.sub(r"[-_]+", " ", slug).strip().capitalize()


def parse_listing(body: str, base_url: str, source: SourceConfig) -> list[Candidate]:
    """Pick article links from a listing page using the source's link pattern.

    A story is often linked several times (image, date, headline); the first link text that
    is not just a date is used as its title."""
    assert source.link_pattern is not None
    pattern = re.compile(source.link_pattern)
    titles: dict[str, str] = {}
    for href, inner in _HREF_RE.findall(body):
        url = normalise_url(urljoin(base_url, html.unescape(href)))
        if not pattern.search(url) or not is_allowed(url, source.allowed_domains):
            continue
        title = clean_text(inner, 300) or ""
        if looks_like_date(title):
            title = ""
        if not titles.get(url):  # keep the first real headline; a date-only link leaves it empty
            titles[url] = title
    return [Candidate(url, title or title_from_url(url), None, None) for url, title in titles.items()]


def discover(source: SourceConfig, fetcher: Fetcher, *, max_age: timedelta) -> list[Candidate]:
    """Return the source's current candidate stories, newest first where known."""
    if source.discovery in ("auto", "feed"):
        feed_url = source.feed_url if source.discovery == "feed" else advertised_feed(source, fetcher)
        assert feed_url is not None
        page = fetcher.get_raw(feed_url)
        if page.status is None or page.status >= 400:
            raise DiscoveryError(f"feed returned HTTP {page.status}")
        candidates = parse_feed(page.body, source, max_age=max_age)
    else:
        assert source.listing_url is not None
        page = fetcher.get_page(source.listing_url)
        if page.status is not None and page.status >= 400:
            raise DiscoveryError(f"listing page returned HTTP {page.status}")
        candidates = parse_listing(page.body, page.url, source)
    return candidates[: source.max_articles_per_run]


def advertised_feed(source: SourceConfig, fetcher: Fetcher) -> str:
    """The first feed the publication's homepage advertises."""
    home = fetcher.get_page(source.homepage)
    if home.status is not None and home.status >= 400:
        raise DiscoveryError(f"homepage returned HTTP {home.status}")
    feeds = find_feed_links(home.body, home.url)
    if not feeds:
        raise DiscoveryError("the homepage does not advertise a feed; set discovery: page")
    return feeds[0]


def find_feed_links(homepage_html: str, base_url: str) -> list[str]:
    """Feeds a site advertises in its <head> (standard RSS/Atom autodiscovery)."""
    links: list[str] = []
    for tag in _FEED_LINK_RE.findall(homepage_html):
        match = _HREF_ATTR_RE.search(tag)
        if match:
            url = urljoin(base_url, html.unescape(match.group(1)))
            if url not in links:
                links.append(url)
    return links
