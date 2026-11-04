from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from pressdigest import db
from pressdigest.browser import Page
from pressdigest.config import Settings
from pressdigest.summarise import ArticleSummary, SummaryResult, TopStory


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    raw: dict[str, Any] = {
        "data_dir": str(tmp_path / "data"),
        "site": {"secure_cookies": False},
        "sources": [
            {"key": "variety", "name": "Variety", "homepage": "https://variety.com/",
             "discovery": "feed", "feed_url": "https://variety.com/feed/",
             "allowed_domains": ["variety.com"], "min_words": 20,
             "paywall_phrases": ["Subscribe to continue reading"]},
            {"key": "deadline", "name": "Deadline", "homepage": "https://deadline.com/",
             "discovery": "feed", "feed_url": "https://deadline.com/feed/",
             "allowed_domains": ["deadline.com"], "min_words": 20},
            {"key": "ft", "name": "Financial Times", "mode": "headlines",
             "homepage": "https://www.ft.com/", "discovery": "feed",
             "feed_url": "https://www.ft.com/rss/home", "allowed_domains": ["ft.com"]},
        ],
    }
    raw.update(overrides)
    return Settings.model_validate(raw)


def rss(items: list[tuple[str, str]], pub_date: str = "Tue, 04 Nov 2026 05:00:00 GMT") -> str:
    entries = "".join(
        f"<item><title>{title}</title><link>{link}</link><description>Teaser for {title}</description>"
        f"<pubDate>{pub_date}</pubDate></item>"
        for title, link in items
    )
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>{entries}</channel></rss>'


def article_html(words: int, extra: str = "") -> str:
    body = " ".join(f"word{i}" for i in range(words))
    return (f"<html><head><title>Story</title></head><body><nav>Home News</nav>"
            f"<article><h1>Story headline</h1><p>{body}.</p><p>{body}.</p></article>"
            f"{extra}<footer>Footer</footer></body></html>")


class FakeFetcher:
    """Serves canned pages; records every URL requested."""

    def __init__(self, pages: dict[str, Page]) -> None:
        self.pages = pages
        self.requested: list[str] = []

    def _serve(self, url: str) -> Page:
        self.requested.append(url)
        if url not in self.pages:
            return Page(url=url, status=404, body="<html>Not found</html>")
        return self.pages[url]

    def get_page(self, url: str) -> Page:
        return self._serve(url)

    def get_raw(self, url: str) -> Page:
        return self._serve(url)


class FakeSummariser:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def summarise_article(self, *, publication: str, title: str, text: str,
                          is_preview: bool) -> SummaryResult:
        self.calls.append({"publication": publication, "title": title, "preview": is_preview})
        return SummaryResult(ArticleSummary(summary=f"Summary of {title}.", theme="Other",
                                            claim_type="reported"))

    def overview(self, items: list[dict[str, Any]], limit: int) -> list[TopStory]:
        if not items:
            return []
        return [TopStory(headline="Big story", summary="It happened.",
                         article_ids=[items[0]["id"]])]


def opener(fetcher: FakeFetcher):  # noqa: ANN201
    @contextmanager
    def _open() -> Iterator[FakeFetcher]:
        yield fetcher

    return _open


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture
def database(settings: Settings) -> Iterator[db.Database]:
    database = db.Database(settings.db_path)
    yield database
    database.close()
