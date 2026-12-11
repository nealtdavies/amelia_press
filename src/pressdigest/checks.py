"""Test one publication's feed or listing page. Shared by the CLI and the admin site."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from .browser import Fetcher
from .config import SourceConfig
from .discovery import (
    DiscoveryError,
    advertised_feed,
    discover,
    find_feed_links,
    parse_feed,
)


@dataclass
class CheckResult:
    ok: bool
    summary: str
    details: list[str] = field(default_factory=list)


def check_source(source: SourceConfig, fetch: Fetcher) -> CheckResult:
    details: list[str] = []
    try:
        if source.discovery in ("auto", "feed"):
            feed_url = (source.feed_url if source.discovery == "feed"
                        else advertised_feed(source, fetch))
            details.append(f"using feed {feed_url}")
            page = fetch.get_raw(feed_url)
            if page.status is None or page.status >= 400:
                raise DiscoveryError(f"HTTP {page.status}")
            items = parse_feed(page.body, source, max_age=timedelta(days=3650))
            if items:
                details.append(f"newest: {items[0].title}")
            return CheckResult(True, f"feed has {len(items)} usable item(s)", details)
        items = discover(source, fetch, max_age=timedelta(days=3650))
        return CheckResult(True, f"listing page gave {len(items)} article link(s)", details)
    except Exception as exc:  # report, so one bad publication never stops the rest
        try:
            home = fetch.get_page(source.homepage)
            feeds = find_feed_links(home.body, home.url)
            if feeds:
                details.append("the site advertises these feeds:")
                details.extend(f"  {url}" for url in feeds)
        except Exception as home_exc:
            details.append(f"could not open homepage either: {home_exc}")
        return CheckResult(False, str(exc), details)
