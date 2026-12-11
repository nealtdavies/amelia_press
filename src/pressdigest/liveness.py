"""Proof of progress, so a stuck server can be spotted and restarted.

Every unit of real work (a scheduler check, a page load, an AI call, an upload) calls
``beat()``. Each of those steps has its own time limit, so while the server is healthy
the gap between beats stays well under ``STALL_LIMIT``. A longer gap means something
is stuck, and the server restarts itself (see ``cli.cmd_serve``).
"""

from __future__ import annotations

import threading
import time
from datetime import timedelta

# Longest silence a healthy server can produce is a slow AI call with its retries
# (about 8 minutes) or an upload (10-minute limit). This leaves a wide margin.
STALL_LIMIT = timedelta(minutes=45)

_lock = threading.Lock()
_last = time.monotonic()
_label = "start"


def beat(label: str) -> None:
    """Record that work is progressing."""
    global _last, _label
    with _lock:
        _last = time.monotonic()
        _label = label


def silence() -> tuple[float, str]:
    """Seconds since the last beat, and what that beat was."""
    with _lock:
        return time.monotonic() - _last, _label


def is_stalled(limit: timedelta = STALL_LIMIT) -> bool:
    return silence()[0] > limit.total_seconds()
