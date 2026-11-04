from datetime import date, datetime, timezone

from conftest import FakeFetcher, FakeSummariser, article_html, opener, rss

from pressdigest import db
from pressdigest.browser import Page
from pressdigest.pipeline import run_digest

DAY = date(2026, 11, 4)


def _recent() -> str:
    return datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")


def _pages() -> dict[str, Page]:
    now = _recent()
    return {
        "https://variety.com/feed/": Page("https://variety.com/feed/", 200, rss([
            ("Full story", "https://variety.com/full/"),
            ("Paywalled story", "https://variety.com/paywall/"),
            ("Outside link", "https://elsewhere.example/x"),
        ], pub_date=now)),
        "https://variety.com/full/": Page("https://variety.com/full/", 200, article_html(80)),
        "https://variety.com/paywall/": Page("https://variety.com/paywall/", 200,
                                             article_html(5, "<p>Subscribe to continue reading</p>")),
        "https://deadline.com/feed/": Page("https://deadline.com/feed/", 200, rss([
            ("Blocked one", "https://deadline.com/b1/"),
            ("Blocked two", "https://deadline.com/b2/"),
        ], pub_date=now)),
        "https://deadline.com/b1/": Page("https://deadline.com/b1/", 403, "<html>denied</html>"),
        "https://deadline.com/b2/": Page("https://deadline.com/b2/", 200, article_html(80)),
        "https://www.ft.com/rss/home": Page("https://www.ft.com/rss/home", 200, rss([
            ("FT headline", "https://www.ft.com/content/abc"),
        ], pub_date=now)),
    }


def test_full_run_records_every_story_honestly(settings, database) -> None:
    fetcher = FakeFetcher(_pages())
    summariser = FakeSummariser()
    detail = run_digest(settings, database, opener(fetcher), summariser,
                        trigger="manual", digest_date=DAY)

    by_url = {a.url: a for a in database.articles_for_date(DAY)}
    assert "https://elsewhere.example/x" not in by_url  # off-domain link never stored or opened
    assert "https://elsewhere.example/x" not in fetcher.requested

    assert by_url["https://variety.com/full/"].status == db.FULL
    assert by_url["https://variety.com/full/"].summary == "Summary of Full story."
    assert by_url["https://variety.com/paywall/"].status == db.LOGIN_REQUIRED
    assert by_url["https://variety.com/paywall/"].summary is None

    # A refusal stops that publication for the run: the second article is not requested.
    assert by_url["https://deadline.com/b1/"].status == db.BLOCKED
    assert by_url["https://deadline.com/b2/"].status == db.BLOCKED
    assert "https://deadline.com/b2/" not in fetcher.requested

    # Headline-only source: listed, never opened, never summarised.
    assert by_url["https://www.ft.com/content/abc"].status == db.HEADLINE
    assert "https://www.ft.com/content/abc" not in fetcher.requested
    assert all(c["publication"] != "Financial Times" for c in summariser.calls)

    health = database.source_health()
    assert health["variety"]["state"] == "login_required"
    assert health["deadline"]["state"] == "blocked"
    assert health["ft"]["state"] == "ok"
    assert detail["issues"]

    overview = database.overview(DAY)
    assert overview and overview["top_stories"][0]["headline"] == "Big story"


def test_second_run_does_not_duplicate(settings, database) -> None:
    fetcher = FakeFetcher(_pages())
    run_digest(settings, database, opener(fetcher), FakeSummariser(), digest_date=DAY)
    first = len(database.articles_for_date(DAY))
    fetcher.requested.clear()
    run_digest(settings, database, opener(fetcher), FakeSummariser(), digest_date=DAY)
    assert len(database.articles_for_date(DAY)) == first
    # Only feeds are re-read; known articles are not opened again.
    assert all("feed" in u or "rss" in u for u in fetcher.requested)


def test_failing_source_does_not_stop_others(settings, database) -> None:
    pages = _pages()
    del pages["https://variety.com/feed/"]  # Variety feed now returns 404
    run_digest(settings, database, opener(FakeFetcher(pages)), FakeSummariser(), digest_date=DAY)
    health = database.source_health()
    assert health["variety"]["state"] == "error"
    assert any(a.source_key == "ft" for a in database.articles_for_date(DAY))


def test_run_is_recorded(settings, database) -> None:
    run_digest(settings, database, opener(FakeFetcher(_pages())), FakeSummariser(),
               trigger="scheduled", digest_date=DAY)
    assert database.has_completed_run(DAY)
    assert database.last_run()["status"] == "completed_with_issues"
