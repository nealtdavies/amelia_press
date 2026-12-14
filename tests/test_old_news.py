"""Stories found without a date (listing pages, undated feeds) must not appear as today's
news when their page says they were published weeks earlier."""

from __future__ import annotations

import sqlite3
from datetime import date

from conftest import FakeFetcher, FakeSummariser, opener

from pressdigest import db
from pressdigest.browser import Page
from pressdigest.export import export_site
from pressdigest.extract import published_date
from pressdigest.pipeline import run_digest

TODAY = date(2026, 12, 14)
WORDS = " ".join(f"word{i}" for i in range(120))


def _article(published: str | None) -> str:
    meta = f'<meta property="article:published_time" content="{published}T08:00:00Z">' if published else ""
    return (f"<html><head><title>T</title>{meta}</head><body><article><h1>Headline</h1>"
            f"<p>{WORDS}.</p><p>{WORDS}.</p></article></body></html>")


def _undated_feed(links: list[tuple[str, str]]) -> str:
    items = "".join(f"<item><title>{t}</title><link>{u}</link></item>" for t, u in links)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>{items}</channel></rss>'


def _pages() -> dict[str, Page]:
    feed = _undated_feed([("Fresh story", "https://variety.com/fresh/"),
                          ("Stale story", "https://variety.com/stale/"),
                          ("Story with no date", "https://variety.com/nodate/")])
    return {
        "https://variety.com/feed/": Page("https://variety.com/feed/", 200, feed),
        "https://variety.com/fresh/": Page("https://variety.com/fresh/", 200, _article("2026-12-14")),
        "https://variety.com/stale/": Page("https://variety.com/stale/", 200, _article("2026-11-27")),
        "https://variety.com/nodate/": Page("https://variety.com/nodate/", 200, _article(None)),
    }


def _by_url(database: db.Database, day: date) -> dict[str, db.Article]:
    return {a.url: a for a in database.articles_for_date(day)}


def test_publish_date_is_read_from_the_page_or_its_address() -> None:
    assert published_date(_article("2026-11-27"), "https://variety.com/x/") == date(2026, 11, 27)
    assert published_date(_article(None), "https://deadline.com/2026/11/25/x/") == date(2026, 11, 25)
    assert published_date(_article(None), "https://variety.com/x/") is None
    assert published_date("not html at all", "https://variety.com/x/") is None


def test_old_news_found_today_is_not_shown_or_summarised(settings, database) -> None:
    summariser = FakeSummariser()
    run_digest(settings, database, opener(FakeFetcher(_pages())), summariser, digest_date=TODAY)
    shown = _by_url(database, TODAY)
    assert "https://variety.com/stale/" not in shown
    assert shown["https://variety.com/fresh/"].summary == "Summary of Fresh story."
    assert shown["https://variety.com/fresh/"].published_at == "2026-12-14"
    assert "https://variety.com/nodate/" in shown  # no date stated: kept
    assert all(c["title"] != "Stale story" for c in summariser.calls)  # no AI spent on it


def test_old_news_is_not_collected_again(settings, database) -> None:
    fetcher = FakeFetcher(_pages())
    run_digest(settings, database, opener(fetcher), FakeSummariser(), digest_date=TODAY)
    fetcher.requested.clear()
    run_digest(settings, database, opener(fetcher), FakeSummariser(), digest_date=TODAY)
    assert "https://variety.com/stale/" not in fetcher.requested


def _add_collected(database: db.Database, url: str, day: date, source: str = "variety",
                   status: str = db.FULL) -> int:
    """A story collected by the earlier version, which did not check dates."""
    article = database.add_article(source_key=source, url=url, title=url.rsplit("/", 2)[-2],
                                   feed_summary=None, published_at=None, digest_date=day)
    database.update_article(article, status=status, summary=f"Summary {url}.", theme="Other",
                            claim_type="reported")
    return article


def test_stories_collected_before_the_update_are_tidied(settings, database) -> None:
    earlier = date(2026, 12, 12)
    _add_collected(database, "https://variety.com/stale/", TODAY)
    _add_collected(database, "https://variety.com/fresh/", TODAY)
    _add_collected(database, "https://variety.com/old2/", earlier)
    _add_collected(database, "https://deadline.com/refused/", TODAY, source="deadline",
                   status=db.BLOCKED)
    database.save_overview(earlier, {"top_stories": []})
    pages = {**_pages(), "https://variety.com/old2/": Page("https://variety.com/old2/", 200,
                                                           _article("2026-11-26"))}
    fetcher = FakeFetcher(pages)
    run_digest(settings, database, opener(fetcher), FakeSummariser(), digest_date=TODAY)

    assert "https://variety.com/stale/" not in _by_url(database, TODAY)
    assert "https://variety.com/fresh/" in _by_url(database, TODAY)
    assert _by_url(database, earlier) == {}
    assert earlier not in database.digest_dates()  # a day left with nothing is not listed
    assert "https://deadline.com/refused/" not in fetcher.requested  # refused: not asked again

    fetcher.requested.clear()
    run_digest(settings, database, opener(fetcher), FakeSummariser(), digest_date=TODAY)
    assert not any(u.endswith(("/fresh/", "/stale/", "/old2/")) for u in fetcher.requested)


def test_published_site_leaves_out_old_news(settings, database) -> None:
    _add_collected(database, "https://variety.com/stale/", TODAY)
    _add_collected(database, "https://variety.com/fresh/", TODAY)
    run_digest(settings, database, opener(FakeFetcher(_pages())), FakeSummariser(), digest_date=TODAY)
    out = settings.data_dir / "site"
    export_site(settings, database, out)
    page = (out / "day" / TODAY.isoformat() / "variety" / "index.html").read_text(encoding="utf-8")
    assert "https://variety.com/fresh/" in page and "https://variety.com/stale/" not in page


def test_database_from_the_earlier_version_is_upgraded(settings) -> None:
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path)
    conn.executescript(db.SCHEMA)  # the earlier schema has no date_checked column
    conn.execute("INSERT INTO articles (source_key, url, title, discovered_at, digest_date, status) "
                 "VALUES ('variety', 'https://variety.com/a/', 'A', '2026-12-14', '2026-12-14', 'full')")
    conn.commit()
    conn.close()
    database = db.Database(settings.db_path)
    try:
        assert [a.url for a in database.undated_to_check(TODAY, 10)] == ["https://variety.com/a/"]
    finally:
        database.close()
