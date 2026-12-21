"""Job persistence (SQLite) and per-job working directories.

SQLite keeps v0.1 dependency-free; the repository interface is deliberately
narrow so it can be swapped for PostgreSQL without touching callers.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from collections.abc import Iterator

from .models import Job, JobStatus, Report, utcnow


class JobStore:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.jobs_dir = data_dir / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = data_dir / "release_me.sqlite3"
        self._lock = threading.Lock()
        with self._connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS jobs (job_id TEXT PRIMARY KEY, body TEXT NOT NULL)"
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self._db_path)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    # ---- directories
    def job_dir(self, job_id: str) -> Path:
        path = (self.jobs_dir / job_id).resolve()
        if path.parent != self.jobs_dir.resolve():
            raise ValueError("Invalid job id")
        return path

    def report_path(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "report.json"

    # ---- jobs
    def save(self, job: Job) -> Job:
        job.updated_at = utcnow()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO jobs (job_id, body) VALUES (?, ?) "
                "ON CONFLICT(job_id) DO UPDATE SET body = excluded.body",
                (job.job_id, job.model_dump_json()),
            )
        return job

    def get(self, job_id: str) -> Job | None:
        with self._connect() as conn:
            row = conn.execute("SELECT body FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return Job.model_validate_json(row[0]) if row else None

    def list_jobs(self) -> list[Job]:
        """All jobs. Linear scan is fine for v1; index the series column on PostgreSQL."""
        with self._connect() as conn:
            rows = conn.execute("SELECT body FROM jobs").fetchall()
        return [Job.model_validate_json(r[0]) for r in rows]

    def set_status(self, job_id: str, status: JobStatus, error: str | None = None) -> Job:
        job = self.get(job_id)
        if job is None:
            raise KeyError(job_id)
        job.status = status
        job.error = error
        return self.save(job)

    # ---- reports
    def save_report(self, report: Report) -> None:
        self.report_path(report.job_id).write_text(report.model_dump_json(indent=2), "utf-8")

    def load_report(self, job_id: str) -> Report | None:
        path = self.report_path(job_id)
        return Report.model_validate_json(path.read_text("utf-8")) if path.exists() else None
