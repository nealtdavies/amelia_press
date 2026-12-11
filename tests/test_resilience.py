"""Outage behaviour: the app must recover on its own once a service comes back."""

import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest
from conftest import FakeFetcher, FakeSummariser, article_html, opener, rss
from fastapi.testclient import TestClient

from pressdigest import db
from pressdigest.browser import Page
from pressdigest.pipeline import run_digest
from pressdigest.scheduler import (
    MAX_CATCH_UPS,
    DailyScheduler,
    heartbeat_path,
    retry_delay,
)
from pressdigest.summarise import AIUnavailable, SummaryResult
from pressdigest.web import create_app

DAY = date(2026, 11, 4)
# 07:00 UTC on 4 Nov is 07:00 in London, after the 06:30 run time.
MORNING = datetime(2026, 11, 4, 7, 0, tzinfo=timezone.utc)


def _recent() -> str:
    return datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")


def _pages() -> dict[str, Page]:
    now = _recent()
    return {
        "https://variety.com/feed/": Page("https://variety.com/feed/", 200, rss([
            ("Story one", "https://variety.com/one/"),
            ("Story two", "https://variety.com/two/"),
        ], pub_date=now)),
        "https://variety.com/one/": Page("https://variety.com/one/", 200, article_html(80)),
        "https://variety.com/two/": Page("https://variety.com/two/", 200, article_html(80)),
        "https://deadline.com/feed/": Page("https://deadline.com/feed/", 200, rss([], pub_date=now)),
        "https://www.ft.com/rss/home": Page("https://www.ft.com/rss/home", 200, rss([], pub_date=now)),
    }


class OutageSummariser(FakeSummariser):
    """Behaves like the AI service during an outage until ``down`` is set to False."""

    def __init__(self) -> None:
        super().__init__()
        self.down = True

    def summarise_article(self, **kwargs):  # noqa: ANN003, ANN201
        if self.down:
            return SummaryResult(None, "AI service error: InternalServerError")
        return super().summarise_article(**kwargs)

    def overview(self, items, limit):  # noqa: ANN001, ANN201
        if self.down:
            raise AIUnavailable("AI service error: InternalServerError")
        return super().overview(items, limit)


class FlakyFetcher(FakeFetcher):
    """Raises on chosen URLs, like a site timing out, until ``down`` is emptied."""

    def __init__(self, pages: dict[str, Page], down: set[str]) -> None:
        super().__init__(pages)
        self.down = down

    def get_page(self, url: str) -> Page:
        if url in self.down:
            self.requested.append(url)
            raise TimeoutError("page load timed out")
        return super().get_page(url)


# Pipeline -----------------------------------------------------------------------

def test_ai_outage_is_caught_up_on_the_next_run(settings, database) -> None:
    fetcher = FakeFetcher(_pages())
    ai = OutageSummariser()
    detail = run_digest(settings, database, opener(fetcher), ai, digest_date=DAY)

    assert all(a.summary is None for a in database.articles_for_date(DAY) if a.status == db.FULL)
    assert database.overview(DAY) is None  # not saved as an empty list
    assert detail["outstanding"] == {"missing_summaries": 2, "failed_pages": 0,
                                     "missing_overview": 0}
    assert any("waiting for the AI service" in issue for issue in detail["issues"])

    ai.down = False
    fetcher.requested.clear()
    detail = run_digest(settings, database, opener(fetcher), ai, trigger="retry", digest_date=DAY)

    full = [a for a in database.articles_for_date(DAY) if a.status == db.FULL]
    assert full and all(a.summary for a in full)
    assert database.overview(DAY)["top_stories"]
    assert not any(detail["outstanding"].values())
    # Catch-up uses the stored text: the articles are not opened again.
    assert "https://variety.com/one/" not in fetcher.requested


def test_failed_page_is_retried_up_to_the_limit(settings, database) -> None:
    fetcher = FlakyFetcher(_pages(), down={"https://variety.com/two/"})
    for _ in range(db.MAX_ATTEMPTS + 1):
        run_digest(settings, database, opener(fetcher), FakeSummariser(), digest_date=DAY)
        two = next(a for a in database.articles_for_date(DAY) if a.url.endswith("/two/"))
        assert two.status == db.FAILED
    assert fetcher.requested.count("https://variety.com/two/") == db.MAX_ATTEMPTS
    assert database.outstanding_work(DAY)["failed_pages"] == 0  # given up; no endless retries


def test_failed_page_recovers_when_site_returns(settings, database) -> None:
    fetcher = FlakyFetcher(_pages(), down={"https://variety.com/two/"})
    run_digest(settings, database, opener(fetcher), FakeSummariser(), digest_date=DAY)
    fetcher.down.clear()
    run_digest(settings, database, opener(fetcher), FakeSummariser(), digest_date=DAY)
    two = next(a for a in database.articles_for_date(DAY) if a.url.endswith("/two/"))
    assert two.status == db.FULL and two.summary


def test_old_database_gains_attempts_column(tmp_path) -> None:
    path = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE articles (id INTEGER PRIMARY KEY, source_key TEXT NOT NULL,
        url TEXT NOT NULL UNIQUE, title TEXT NOT NULL, feed_summary TEXT, published_at TEXT,
        discovered_at TEXT NOT NULL, digest_date TEXT NOT NULL, status TEXT NOT NULL,
        word_count INTEGER, body_text TEXT, summary TEXT, theme TEXT, claim_type TEXT,
        error TEXT)""")
    conn.execute("INSERT INTO articles (source_key, url, title, discovered_at, digest_date, status) "
                 "VALUES ('variety', 'https://variety.com/x/', 'Old', '2026-11-01', '2026-11-01', "
                 "'failed')")
    conn.commit()
    conn.close()
    database = db.Database(path)
    try:
        [article] = database.articles_for_date(date(2026, 11, 1))
        assert article.attempts == 0
    finally:
        database.close()


# Scheduler ----------------------------------------------------------------------

def test_retry_delays_back_off_then_stay_hourly() -> None:
    minutes = [retry_delay(n).total_seconds() / 60 for n in range(1, 8)]
    assert minutes == [5, 15, 30, 60, 60, 60, 60]


class FakeRunner:
    """Stands in for the real run. Fails while ``fail`` is True."""

    def __init__(self, settings, database) -> None:  # noqa: ANN001
        self.settings, self.database = settings, database
        self.fail = True
        self.triggers: list[str] = []

    def __call__(self, trigger: str) -> None:
        self.triggers.append(trigger)
        run_id = self.database.start_run(DAY, trigger)
        if self.fail:
            self.database.finish_run(run_id, "failed", {"error": "APIConnectionError"})
            raise ConnectionError("Cloudflare is down")
        self.database.finish_run(run_id, "completed")


def test_scheduler_keeps_retrying_through_a_long_outage(settings, database) -> None:
    runner = FakeRunner(settings, database)
    scheduler = DailyScheduler(settings, database, runner)
    now = MORNING
    attempts_at: list[datetime] = []
    # Four hours of outage, checked every minute.
    for _ in range(4 * 60):
        if scheduler.tick(now):
            attempts_at.append(now)
        now += timedelta(minutes=1)
    gaps = [(b - a).total_seconds() / 60 for a, b in zip(attempts_at, attempts_at[1:], strict=False)]
    assert gaps[:4] == [5, 15, 30, 60]
    assert len(attempts_at) >= 6  # never gives up for the day

    runner.fail = False  # outage over
    while not database.has_completed_run(DAY):
        scheduler.tick(now)
        now += timedelta(minutes=1)
        assert now < MORNING + timedelta(hours=6), "did not recover within an hour of the outage"
    # And once done, it stops running.
    count = len(runner.triggers)
    for _ in range(120):
        scheduler.tick(now)
        now += timedelta(minutes=1)
    assert len(runner.triggers) == count


def test_scheduler_survives_errors_inside_a_check(settings, database, monkeypatch) -> None:
    scheduler = DailyScheduler(settings, database, FakeRunner(settings, database))

    def broken(*_args, **_kwargs):  # noqa: ANN002, ANN003, ANN202
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("pressdigest.scheduler.is_due", broken)
    monkeypatch.setattr("pressdigest.scheduler.CHECK_INTERVAL_SECONDS", 0.01)
    scheduler.start()
    try:
        import time
        time.sleep(0.2)
        assert scheduler.is_alive()  # the loop logged the error and carried on
    finally:
        scheduler.stop()


def test_catch_up_runs_after_ai_outage_then_stop(settings, database) -> None:
    triggers: list[str] = []
    outstanding = {"value": 2}

    def run(trigger: str) -> None:
        triggers.append(trigger)
        run_id = database.start_run(DAY, trigger)
        database.finish_run(run_id, "completed_with_issues")

    scheduler = DailyScheduler(settings, database, run)
    database.outstanding_work = lambda _day: {  # type: ignore[method-assign]
        "missing_summaries": outstanding["value"], "failed_pages": 0, "missing_overview": 0}
    now = MORNING
    for _ in range(24 * 60 // 2):
        scheduler.tick(now)
        now += timedelta(minutes=2)
        if now.hour >= 12:
            break
    assert triggers[0] == "scheduled"
    assert triggers.count("retry") == MAX_CATCH_UPS  # capped, so a lasting fault cannot loop


def test_catch_up_stops_once_work_is_done(settings, database) -> None:
    triggers: list[str] = []
    outstanding = {"value": 3}

    def run(trigger: str) -> None:
        triggers.append(trigger)
        run_id = database.start_run(DAY, trigger)
        database.finish_run(run_id, "completed_with_issues" if outstanding["value"] else "completed")
        if trigger == "retry":
            outstanding["value"] = 0  # the AI service is back

    database.outstanding_work = lambda _day: {  # type: ignore[method-assign]
        "missing_summaries": outstanding["value"], "failed_pages": 0, "missing_overview": 0}
    scheduler = DailyScheduler(settings, database, run)
    now = MORNING
    for _ in range(240):
        scheduler.tick(now)
        now += timedelta(minutes=1)
    assert triggers == ["scheduled", "retry"]


def test_heartbeat_written_every_check(settings, database) -> None:
    scheduler = DailyScheduler(settings, database, FakeRunner(settings, database))
    scheduler.tick(MORNING - timedelta(hours=2))  # before run time: nothing runs
    assert heartbeat_path(settings).read_text().startswith("2026-11-04T05:00")


# Health endpoint ----------------------------------------------------------------

@pytest.mark.parametrize(("healthy", "status"), [(True, 200), (False, 503)])
def test_healthz_reports_scheduler(settings, database, healthy, status) -> None:
    client = TestClient(create_app(settings, database, is_healthy=lambda: healthy))
    assert client.get("/healthz").status_code == status


def test_publication_outage_triggers_catch_up(settings, database) -> None:
    """A site that was down at run time is tried again later the same day."""
    pages = _pages()
    variety_feed = pages.pop("https://variety.com/feed/")
    fetcher = FakeFetcher(pages)

    def run(trigger: str) -> None:
        run_digest(settings, database, opener(fetcher), FakeSummariser(),
                   trigger=trigger, digest_date=DAY)

    scheduler = DailyScheduler(settings, database, run)
    assert scheduler.tick(MORNING) == "scheduled"
    assert database.source_health()["variety"]["state"] == "error"
    assert not database.articles_for_date(DAY)

    pages["https://variety.com/feed/"] = variety_feed  # the site is back
    now = MORNING
    while database.source_health()["variety"]["state"] == "error":
        now += timedelta(minutes=1)
        scheduler.tick(now)
        assert now < MORNING + timedelta(hours=1)
    assert {a.url for a in database.articles_for_date(DAY)} >= {
        "https://variety.com/one/", "https://variety.com/two/"}
