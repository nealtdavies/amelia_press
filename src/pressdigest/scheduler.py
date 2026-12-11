"""Scheduling inside the server process.

Every minute the scheduler checks whether there is work to do:

* the first run of the day starts at ``run_time`` (if the machine was off then, as soon as
  the server is back);
* after that it looks for new stories every ``refresh_hours`` until ``refresh_until``;
* when something failed (a run, or only the upload), it tries again after 5, 15, 30 and
  60 minutes, then every hour until it succeeds. It never gives up, so an outage of any
  length recovers by itself once the outage ends.

One unexpected error never stops the scheduler: every check is guarded, and each check
records a heartbeat so a stuck server can be spotted (see ``liveness``).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from . import liveness
from .config import Settings
from .db import Database
from .pipeline import RunAlreadyInProgress, today_local

log = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 60
RETRY_DELAYS = (timedelta(minutes=5), timedelta(minutes=15), timedelta(minutes=30),
                timedelta(minutes=60))
# After this many failures in a row (about two hours), tell the operator. Retries continue.
ALERT_AFTER_FAILURES = 4


def is_due(settings: Settings, database: Database, now: datetime | None = None) -> bool:
    """True when the first scheduled run of the day is still to do, or a refresh is."""
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(settings.schedule.tz)
    if local.time() < settings.schedule.run_time:
        return False
    today = today_local(settings, now)
    if not database.has_completed_run(today):
        return True
    schedule = settings.schedule
    if schedule.refresh_hours <= 0 or local.time() >= schedule.refresh_until:
        return False
    last = database.last_completed_at(today)
    return last is None or now - last >= timedelta(hours=schedule.refresh_hours)


def retry_delay(failures: int) -> timedelta:
    """Wait before the next attempt, after ``failures`` failures in a row (1 or more)."""
    return RETRY_DELAYS[min(failures, len(RETRY_DELAYS)) - 1]


class DailyScheduler:
    def __init__(self, settings: Settings, database: Database, run: Callable[[], object], *,
                 retry: Callable[[], object] | None = None,
                 needs_retry: Callable[[], bool] | None = None,
                 on_failing: Callable[[int], None] | None = None,
                 on_recovered: Callable[[], None] | None = None) -> None:
        """
        ``run``          a full run (find, read, summarise, upload). Returns False, or
                         raises, when something failed and should be tried again.
        ``retry``        what to do when an attempt is retried and no full run is due.
                         Defaults to ``run``; the server passes a cheaper step that only
                         repeats the part that failed (such as the upload).
        ``needs_retry``  True while work is outstanding outside the schedule, such as an
                         upload that failed after a manual run.
        ``on_failing``   called once when failures reach ``ALERT_AFTER_FAILURES``.
        ``on_recovered`` called on the first success after ``on_failing``.
        """
        self._settings = settings
        self._database = database
        self._run = run
        self._retry = retry or run
        self._needs_retry = needs_retry or (lambda: False)
        self._on_failing = on_failing
        self._on_recovered = on_recovered
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="daily-scheduler", daemon=True)
        self.failures = 0
        self.retry_after: datetime | None = None
        self._alerted = False

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def tick(self, now: datetime | None = None) -> None:
        """One check: start whatever is due. Called every minute by the loop."""
        now = now or datetime.now(timezone.utc)
        liveness.beat("scheduler check")
        if self.retry_after is not None and now < self.retry_after:
            return
        if is_due(self._settings, self._database, now):
            step, kind = self._run, "run"
        elif self.retry_after is not None or self._needs_retry():
            step, kind = self._retry, "retry"
        else:
            return
        try:
            ok = step()
        except RunAlreadyInProgress:
            return  # a manual run is under way; check again next minute
        except Exception:
            log.exception("scheduled %s failed", kind)
            ok = False
        if ok is False:
            self._record_failure(now)
        else:
            self._record_success()

    def _record_failure(self, now: datetime) -> None:
        self.failures += 1
        delay = retry_delay(self.failures)
        self.retry_after = now + delay
        log.warning("attempt failed (%s in a row); trying again in %s minutes",
                    self.failures, int(delay.total_seconds() // 60))
        if self.failures >= ALERT_AFTER_FAILURES and not self._alerted:
            self._alerted = True
            self._notify(self._on_failing, self.failures)

    def _record_success(self) -> None:
        if self._alerted:
            log.info("recovered after %s failed attempt(s)", self.failures)
            self._notify(self._on_recovered)
        self.failures = 0
        self.retry_after = None
        self._alerted = False

    @staticmethod
    def _notify(callback: Callable[..., None] | None, *args: object) -> None:
        if callback is None:
            return
        try:
            callback(*args)
        except Exception:
            log.exception("could not send the alert")

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                # For example the database being briefly unavailable. Never let the loop end.
                log.exception("scheduler check failed; will check again in a minute")
            self._stop.wait(CHECK_INTERVAL_SECONDS)
