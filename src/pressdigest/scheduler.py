"""Scheduling inside the server process.

Every minute the scheduler checks whether a run is due:

* the first run of the day starts at ``run_time`` (if the machine was off then, as soon as
  the server is back);
* after that it looks for new stories every ``refresh_hours`` until ``refresh_until``;
* a run that fails (or whose upload fails) is tried again after ``retry_minutes``.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from .config import Settings
from .db import Database
from .pipeline import RunAlreadyInProgress, today_local

log = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 60
MAX_FAILURES_PER_DAY = 8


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


class DailyScheduler:
    def __init__(self, settings: Settings, database: Database, run: Callable[[], object],
                 on_give_up: Callable[[], None] | None = None) -> None:
        """``run`` returns False (or raises) when something failed and should be retried."""
        self._settings = settings
        self._database = database
        self._run = run
        self._on_give_up = on_give_up
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="daily-scheduler", daemon=True)
        self._failures_today = 0
        self._retry_after: datetime | None = None

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _failed(self, now: datetime) -> None:
        self._failures_today += 1
        self._retry_after = now + timedelta(minutes=self._settings.schedule.retry_minutes)

    def _loop(self) -> None:
        last_day = None
        while not self._stop.is_set():
            now = datetime.now(timezone.utc)
            today = today_local(self._settings, now)
            if today != last_day:
                self._failures_today = 0
                self._retry_after = None
                last_day = today
            waiting = self._retry_after is not None and now < self._retry_after
            # Give up for the day after repeated failures (a manual run still works).
            if (not waiting and self._failures_today < MAX_FAILURES_PER_DAY
                    and (self._retry_after is not None or is_due(self._settings, self._database, now))):
                try:
                    ok = self._run()
                except RunAlreadyInProgress:
                    ok = True
                except Exception:
                    log.exception("scheduled run failed (attempt %s)", self._failures_today + 1)
                    ok = False
                if ok is False:
                    self._failed(now)
                    if self._failures_today >= MAX_FAILURES_PER_DAY:
                        log.error("giving up for today after %s failures", self._failures_today)
                        if self._on_give_up:
                            self._on_give_up()
                    else:
                        log.warning("will try again in %s minutes",
                                    self._settings.schedule.retry_minutes)
                else:
                    self._failures_today = 0
                    self._retry_after = None
            self._stop.wait(CHECK_INTERVAL_SECONDS)
