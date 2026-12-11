"""Daily scheduling inside the server process.

Every minute the scheduler decides whether to run:

- The day's main run is due from the configured time until it succeeds. If the
  machine was off at that time, it runs as soon as the server is back.
- A failed run (for example during an internet or AI outage) is retried after
  5, 15, 30 and 60 minutes, then hourly, with no daily limit, so the day
  recovers on its own once the outage ends.
- After a successful run, a catch-up run is made if anything is still fixable:
  summaries the AI could not write, top stories not built, pages that failed
  to load, or publications whose story list could not be fetched. Catch-ups follow the same back-off and stop after MAX_CATCH_UPS a day.
- Nothing inside a check can stop the loop: every error is logged and the next
  check goes ahead.

Each check also writes a heartbeat file, which the separate watchdog reads to
confirm the scheduler is alive.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .config import Settings
from .db import Database
from .pipeline import RunAlreadyInProgress, today_local

log = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 60
RETRY_DELAYS = tuple(timedelta(minutes=m) for m in (5, 15, 30, 60))
MAX_CATCH_UPS = 6
HEARTBEAT_FILE = "scheduler-heartbeat.txt"


def retry_delay(attempt: int) -> timedelta:
    """Wait before retry number ``attempt`` (1-based); hourly after the last step."""
    return RETRY_DELAYS[min(attempt, len(RETRY_DELAYS)) - 1]


def past_run_time(settings: Settings, now: datetime) -> bool:
    return now.astimezone(settings.schedule.tz).time() >= settings.schedule.run_time


def is_due(settings: Settings, database: Database, now: datetime | None = None) -> bool:
    """True when today's main run should happen: after run time and not yet succeeded."""
    now = now or datetime.now(timezone.utc)
    if not past_run_time(settings, now):
        return False
    return not database.has_completed_run(today_local(settings, now))


def heartbeat_path(settings: Settings) -> Path:
    return settings.data_dir / HEARTBEAT_FILE


class DailyScheduler:
    def __init__(self, settings: Settings, database: Database,
                 run: Callable[[str], object]) -> None:
        """``run`` is called with the trigger: "scheduled" or "retry" (a catch-up)."""
        self._settings = settings
        self._database = database
        self._run = run
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="daily-scheduler", daemon=True)
        self._day: date | None = None
        self._attempts = 0          # consecutive unsuccessful attempts today
        self._catch_ups = 0         # catch-up runs made today
        self._next_attempt: datetime | None = None

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # never let one bad check end the schedule
                log.exception("scheduler check failed; will check again shortly")
            self._stop.wait(CHECK_INTERVAL_SECONDS)

    def tick(self, now: datetime | None = None) -> str | None:
        """One check. Returns what it did ("scheduled", "retry") or None. Public for tests."""
        now = now or datetime.now(timezone.utc)
        self._write_heartbeat(now)

        today = today_local(self._settings, now)
        if today != self._day:
            self._day, self._attempts, self._catch_ups, self._next_attempt = today, 0, 0, None

        if self._next_attempt is not None and now < self._next_attempt:
            return None

        if is_due(self._settings, self._database, now):
            trigger = "scheduled"
        elif (past_run_time(self._settings, now) and self._catch_ups < MAX_CATCH_UPS
              and self._work_left(today)):
            trigger = "retry"
            self._catch_ups += 1
        else:
            self._attempts, self._next_attempt = 0, None
            return None

        try:
            self._run(trigger)
        except RunAlreadyInProgress:
            return None
        except Exception:
            log.exception("%s run failed", trigger)

        if is_due(self._settings, self._database, now) or self._work_left(today):
            self._attempts += 1
            self._next_attempt = now + retry_delay(self._attempts)
            log.warning("day %s not finished; next attempt at %s (attempt %s)",
                        today, self._next_attempt.isoformat(timespec="minutes"),
                        self._attempts + 1)
        else:
            self._attempts, self._next_attempt = 0, None
        return trigger

    def _work_left(self, today: date) -> bool:
        """Anything a later run could still fix, including publications whose
        story list could not be fetched (for example their site was down)."""
        if any(self._database.outstanding_work(today).values()):
            return True
        health = self._database.source_health()
        return any(health[s.key]["state"] == "error"
                   for s in self._settings.enabled_sources() if s.key in health)

    def _write_heartbeat(self, now: datetime) -> None:
        try:
            path = heartbeat_path(self._settings)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(now.isoformat(timespec="seconds"), encoding="utf-8")
        except OSError:
            log.exception("could not write scheduler heartbeat")
