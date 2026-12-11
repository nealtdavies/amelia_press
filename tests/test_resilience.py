"""Outages and stuck steps: the server must recover by itself and never wait forever."""

from __future__ import annotations

import os
import sys
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone

import pytest
from conftest import FakeFetcher, FakeSummariser, article_html, opener, rss

from pressdigest import browser, cli, db, liveness, pipeline, publish, scheduler
from pressdigest.browser import Page
from pressdigest.pipeline import run_digest
from pressdigest.scheduler import ALERT_AFTER_FAILURES, DailyScheduler, retry_delay
from pressdigest.summarise import SummaryResult

DAY = date(2026, 11, 4)
# 07:00 in London on DAY: after the 06:30 run time.
MORNING = datetime(2026, 11, 4, 7, 0, tzinfo=timezone.utc)


def _now_rss(items: list[tuple[str, str]]) -> str:
    return rss(items, pub_date=datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT"))


# Scheduler ---------------------------------------------------------------------

class _Steps:
    """Stands in for the server's run and retry steps, failing as told."""

    def __init__(self, database: db.Database, fail_runs: int = 0, fail_retries: int = 0) -> None:
        self.database = database
        self.fail_runs = fail_runs
        self.fail_retries = fail_retries
        self.runs = 0
        self.retries = 0

    def run(self) -> bool:
        self.runs += 1
        run_id = self.database.start_run(DAY, "scheduled")
        if self.runs <= self.fail_runs:
            self.database.finish_run(run_id, "failed")
            raise RuntimeError("simulated outage")
        self.database.finish_run(run_id, "completed")
        return self.fail_retries == 0  # the run worked; False means its upload failed

    def retry(self) -> bool:
        self.retries += 1
        return self.retries > self.fail_retries


def _drive(sched: DailyScheduler, start: datetime, minutes: int) -> None:
    """Advance the clock a minute at a time, as the real loop does."""
    for minute in range(minutes):
        sched.tick(start + timedelta(minutes=minute))


def test_retry_delays_back_off_then_stay_hourly() -> None:
    assert [retry_delay(n).total_seconds() / 60 for n in range(1, 8)] == [5, 15, 30, 60, 60, 60, 60]


def test_long_outage_never_gives_up_and_recovers_by_itself(settings, database) -> None:
    # The run fails for 20 attempts in a row (about 17 hours), then the outage ends.
    steps = _Steps(database, fail_runs=20)
    alerts: list[object] = []
    sched = DailyScheduler(settings, database, steps.run,
                           on_failing=lambda n: alerts.append(("failing", n)),
                           on_recovered=lambda: alerts.append("recovered"))
    _drive(sched, MORNING, minutes=20 * 60)
    assert steps.runs == 21  # the old version stopped for the day after 8
    assert database.has_completed_run(DAY)
    assert sched.failures == 0 and sched.retry_after is None
    assert alerts == [("failing", ALERT_AFTER_FAILURES), "recovered"]  # one alert, one all-clear


def test_failed_upload_retries_only_the_upload(settings, database) -> None:
    steps = _Steps(database, fail_retries=3)
    sched = DailyScheduler(settings, database, steps.run, retry=steps.retry)
    _drive(sched, MORNING, minutes=3 * 60)
    assert steps.runs == 1        # the stories were read and summarised once
    assert steps.retries == 4     # the upload alone was retried until it worked
    assert sched.failures == 0


def test_outstanding_upload_is_retried_without_a_scheduled_run(settings, database) -> None:
    run_id = database.start_run(DAY, "scheduled")
    database.finish_run(run_id, "completed")  # nothing due
    pending = {"upload": True}

    def upload() -> bool:
        pending["upload"] = False
        return True

    sched = DailyScheduler(settings, database, lambda: pytest.fail("no run is due"),
                           retry=upload, needs_retry=lambda: pending["upload"])
    sched.tick(MORNING)
    assert pending["upload"] is False


def test_scheduler_loop_survives_unexpected_errors(settings, database, monkeypatch) -> None:
    monkeypatch.setattr(scheduler, "CHECK_INTERVAL_SECONDS", 0.01)
    calls = {"n": 0}

    def broken_is_due(*_args, **_kwargs) -> bool:
        calls["n"] += 1
        raise OSError("database is locked")

    monkeypatch.setattr(scheduler, "is_due", broken_is_due)
    sched = DailyScheduler(settings, database, lambda: True)
    sched.start()
    try:
        deadline = time.monotonic() + 5
        while calls["n"] < 5 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert calls["n"] >= 5 and sched.is_alive()  # the old loop died on the first error
    finally:
        sched.stop()


def test_each_check_records_a_heartbeat(settings, database) -> None:
    liveness.beat("test")
    time.sleep(0.05)
    DailyScheduler(settings, database, lambda: True).tick(datetime(2026, 11, 4, 5, 0, tzinfo=timezone.utc))
    assert liveness.silence()[1] == "scheduler check" and liveness.silence()[0] < 0.05


# Pipeline ------------------------------------------------------------------------

def _story_pages() -> dict[str, Page]:
    return {
        "https://variety.com/feed/": Page("https://variety.com/feed/", 200,
                                          _now_rss([("Story", "https://variety.com/s/")])),
        "https://variety.com/s/": Page("https://variety.com/s/", 200, article_html(80)),
    }


class _FlakyFetcher(FakeFetcher):
    """Article pages fail to load (a network drop) while ``down`` is True."""

    def __init__(self, pages: dict[str, Page]) -> None:
        super().__init__(pages)
        self.down = True

    def get_page(self, url: str) -> Page:
        if self.down:
            self.requested.append(url)
            raise TimeoutError("net::ERR_INTERNET_DISCONNECTED")
        return super().get_page(url)


def test_pages_that_failed_to_load_are_tried_again(settings, database) -> None:
    fetcher = _FlakyFetcher(_story_pages())
    run_digest(settings, database, opener(fetcher), FakeSummariser(), digest_date=DAY)
    article = next(a for a in database.articles_for_date(DAY) if a.url == "https://variety.com/s/")
    assert article.status == db.FAILED

    fetcher.down = False
    run_digest(settings, database, opener(fetcher), FakeSummariser(), digest_date=DAY)
    article = next(a for a in database.articles_for_date(DAY) if a.url == "https://variety.com/s/")
    assert article.status == db.FULL and article.summary == "Summary of Story."


class _AIOutage(FakeSummariser):
    def __init__(self) -> None:
        super().__init__()
        self.down = True

    def summarise_article(self, **kwargs) -> SummaryResult:  # noqa: ANN003
        if self.down:
            self.calls.append(kwargs)
            return SummaryResult(None, "AI service error: APIConnectionError")
        return super().summarise_article(**kwargs)


def test_summaries_missed_during_an_ai_outage_are_filled_in(settings, database) -> None:
    fetcher = FakeFetcher(_story_pages())
    ai = _AIOutage()
    run_digest(settings, database, opener(fetcher), ai, digest_date=DAY)
    article = next(a for a in database.articles_for_date(DAY) if a.url == "https://variety.com/s/")
    assert article.status == db.FULL and article.summary is None

    ai.down = False
    fetcher.requested.clear()
    run_digest(settings, database, opener(fetcher), ai, digest_date=DAY)
    article = next(a for a in database.articles_for_date(DAY) if a.url == "https://variety.com/s/")
    assert article.summary == "Summary of Story." and article.error is None
    assert "https://variety.com/s/" not in fetcher.requested  # stored text reused, page not reloaded
    assert database.overview(DAY)["top_stories"]


def test_run_reports_when_no_publication_could_be_reached(settings, database) -> None:
    detail = run_digest(settings, database, opener(FakeFetcher({})), FakeSummariser(), digest_date=DAY)
    assert detail["all_unreachable"] is True
    detail = run_digest(settings, database, opener(FakeFetcher(_story_pages())), FakeSummariser(),
                        digest_date=DAY)
    assert detail["all_unreachable"] is False


def test_blocked_sites_are_not_retried(settings, database) -> None:
    pages = {"https://deadline.com/feed/": Page("https://deadline.com/feed/", 200,
                                                _now_rss([("B", "https://deadline.com/b/")])),
             "https://deadline.com/b/": Page("https://deadline.com/b/", 403, "<html>denied</html>")}
    fetcher = FakeFetcher(pages)
    run_digest(settings, database, opener(fetcher), FakeSummariser(), digest_date=DAY)
    fetcher.requested.clear()
    run_digest(settings, database, opener(fetcher), FakeSummariser(), digest_date=DAY)
    assert "https://deadline.com/b/" not in fetcher.requested


# Shared browser ------------------------------------------------------------------

def test_run_does_not_wait_forever_for_the_browser(settings, monkeypatch) -> None:
    monkeypatch.setattr(cli, "BROWSER_WAIT_MINUTES", 0.002)  # about 0.1 seconds
    lock = threading.Lock()
    lock.acquire()  # a sign-in window is open
    started = time.monotonic()
    with pytest.raises(cli.BrowserBusy), cli._open_fetcher(settings, lock)():
        pass
    assert time.monotonic() - started < 5


def test_browser_wait_outlasts_the_sign_in_window() -> None:
    assert cli.BROWSER_WAIT_MINUTES > browser.SIGNIN_WINDOW_MINUTES


def test_lock_is_released_after_a_run(settings, monkeypatch) -> None:
    @contextmanager
    def fake(profile, cfg):
        yield object()

    monkeypatch.setattr(cli.browser, "fetcher", fake)
    lock = threading.Lock()
    with cli._open_fetcher(settings, lock)():
        assert lock.locked()
    assert not lock.locked()


def test_sign_in_window_waits_with_a_time_limit(settings, monkeypatch) -> None:
    seen: dict[str, object] = {}

    class _Context:
        pages: list = []

        def new_page(self):  # noqa: ANN202
            return type("P", (), {"goto": lambda *a, **k: None})()

        def wait_for_event(self, event: str, timeout: float) -> None:
            seen.update(event=event, timeout=timeout)
            raise browser.PlaywrightTimeout("Timeout exceeded")

    @contextmanager
    def fake_open(*_args, **_kwargs):
        yield _Context()

    monkeypatch.setattr(browser, "open_browser", fake_open)
    closed_by_user = browser.interactive_login(settings.profile_dir, settings.browser,
                                               ["https://example.com/"])
    assert closed_by_user is False
    assert seen == {"event": "close", "timeout": browser.SIGNIN_WINDOW_MINUTES * 60_000}


CHROMIUM = "/opt/pw-browsers/chromium"


@pytest.mark.skipif(not (os.path.exists(CHROMIUM) and os.environ.get("DISPLAY")),
                    reason="needs Chromium and a display (run under xvfb-run)")
def test_real_sign_in_window_closes_itself(settings) -> None:
    cfg = settings.browser.model_copy(update={"executable_path": CHROMIUM})
    started = time.monotonic()
    closed_by_user = browser.interactive_login(settings.profile_dir, cfg, ["about:blank"],
                                               minutes=0.05)  # 3 seconds
    assert closed_by_user is False
    assert time.monotonic() - started < 60


# Upload ----------------------------------------------------------------------------

def test_upload_timeout_ends_the_whole_process_tree(tmp_path) -> None:
    # Like wrangler.cmd starting node: the child starts a grandchild that keeps the output
    # open. Reading a pipe here would never finish; the runner must still return.
    marker = tmp_path / "grandchild.pid"
    script = (
        "import subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        f"open({str(marker)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(120)\n"
    )
    started = time.monotonic()
    code, _ = publish.run_wrangler([sys.executable, "-c", script], dict(os.environ), tmp_path,
                                   timeout=3)
    assert code is None
    assert time.monotonic() - started < 30
    assert not _running(int(marker.read_text()))


def _running(pid: int) -> bool:
    """True if the process exists and is not a zombie (ended, awaiting clean-up)."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            with open(f"/proc/{pid}/status") as status:
                state = next(line for line in status if line.startswith("State:"))
        except FileNotFoundError:
            return False
        if "Z" in state.split()[1]:
            return False
        time.sleep(0.1)
    return True


def test_upload_output_and_exit_code_are_returned(tmp_path) -> None:
    code, output = publish.run_wrangler(
        [sys.executable, "-c", "import sys; print('deployed'); sys.exit(2)"], dict(os.environ), tmp_path)
    assert code == 2 and output == "deployed"


# Stall watch -----------------------------------------------------------------------

def _watch_once(settings, monkeypatch, *, alive: bool) -> list[int]:
    exits: list[int] = []

    def fake_exit(code: int) -> None:
        exits.append(code)
        threading.Event().wait()  # park the watch thread for good, as os._exit would end it

    monkeypatch.setattr(cli.os, "_exit", fake_exit)
    monkeypatch.setattr(cli, "STALL_CHECK_SECONDS", 0.01)
    monkeypatch.setattr(cli.alerts, "send", lambda *a, **k: True)
    monkeypatch.setattr(cli.logging, "shutdown", lambda: None)
    sched = type("S", (), {"is_alive": lambda self: alive})()
    cli._start_stall_watch(settings, sched)
    time.sleep(0.3)
    return exits


def test_stuck_server_restarts_itself(settings, monkeypatch) -> None:
    monkeypatch.setattr(liveness, "STALL_LIMIT", timedelta(seconds=0))
    liveness.beat("page load")
    assert _watch_once(settings, monkeypatch, alive=True)[:1] == [cli.STALL_EXIT_CODE]


def test_dead_scheduler_restarts_the_server(settings, monkeypatch) -> None:
    liveness.beat("scheduler check")
    assert _watch_once(settings, monkeypatch, alive=False)[:1] == [cli.STALL_EXIT_CODE]


def test_healthy_server_is_left_alone(settings, monkeypatch) -> None:
    liveness.beat("scheduler check")
    assert _watch_once(settings, monkeypatch, alive=True) == []


def test_stall_limit_exceeds_every_step_time_limit() -> None:
    from pressdigest.summarise import REQUEST_TIMEOUT_SECONDS

    limit = liveness.STALL_LIMIT.total_seconds()
    assert publish.DEPLOY_TIMEOUT_SECONDS < limit
    assert REQUEST_TIMEOUT_SECONDS * 5 < limit  # one AI request and its four retries
    assert cli.BROWSER_WAIT_MINUTES * 60 < limit
    assert pipeline.MAX_ITEM_AGE  # imported so the module is loaded for the checks above
