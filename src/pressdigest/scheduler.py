"""Daily scheduling inside the server process.

Every minute the scheduler checks whether today's run is due and not yet done.
If the machine was off at the scheduled time, the run happens as soon as the
server is back.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime, timezone

from .config import Settings
from .db import Database
from .pipeline import RunAlreadyInProgress, today_local

log = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 60


def is_due(settings: Settings, database: Database, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(settings.schedule.tz)
    if local.time() < settings.schedule.run_time:
        return False
    return not database.has_completed_run(today_local(settings, now))


class DailyScheduler:
    def __init__(self, settings: Settings, database: Database, run: Callable[[], object]) -> None:
        self._settings = settings
        self._database = database
        self._run = run
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="daily-scheduler", daemon=True)
        self._failures_today = 0

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _loop(self) -> None:
        last_day = None
        while not self._stop.is_set():
            today = today_local(self._settings)
            if today != last_day:
                self._failures_today = 0
                last_day = today
            # After three failed attempts in a day, wait for tomorrow (or a manual run).
            if self._failures_today < 3 and is_due(self._settings, self._database):
                try:
                    self._run()
                except RunAlreadyInProgress:
                    pass
                except Exception:
                    self._failures_today += 1
                    log.exception("scheduled run failed (attempt %s)", self._failures_today)
            self._stop.wait(CHECK_INTERVAL_SECONDS)
