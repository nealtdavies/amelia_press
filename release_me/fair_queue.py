"""Scans waiting to start, handed out so that companies take turns.

First come, first served would let one company's batch hold up everyone else. Here each company with something
waiting gets one scan per turn, and its own scans stay in the order they were sent.
"""

from __future__ import annotations

from collections import deque
from threading import Lock


def _next(line: dict[str, deque[str]]) -> str:
    """Take the next scan from ``line``, whose order says whose turn it is."""
    company = next(iter(line))
    jobs = line.pop(company)
    job_id = jobs.popleft()
    if jobs:
        line[company] = jobs  # to the back, behind every other company that is waiting
    return job_id


class FairQueue:
    def __init__(self) -> None:
        self._waiting: dict[str, deque[str]] = {}  # company -> its waiting scans, oldest first
        self._lock = Lock()

    def add(self, company_id: str, job_id: str) -> None:
        with self._lock:
            self._waiting.setdefault(company_id, deque()).append(job_id)

    def take(self) -> str | None:
        with self._lock:
            return _next(self._waiting) if self._waiting else None

    def ahead_of(self, job_id: str) -> int | None:
        """How many waiting scans will start before this one, or ``None`` when it is not waiting."""
        with self._lock:
            line = {company: deque(jobs) for company, jobs in self._waiting.items()}
        ahead = 0
        while line:
            if _next(line) == job_id:
                return ahead
            ahead += 1
        return None
