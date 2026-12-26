"""Job persistence and per-job working directories."""

from __future__ import annotations

import shutil
from pathlib import Path

from .db import Database
from .models import Job, JobStatus, Report, utcnow

REPORT_FILE = "report.json"
REVIEW_FILE = "review.json"  # the reviewer's decisions and sign-offs


def job_folder(jobs_dir: Path, job_id: str) -> Path:
    """The folder of one job, which is always directly inside ``jobs_dir``."""
    path = (jobs_dir / job_id).resolve()
    if path.parent != jobs_dir.resolve():
        raise ValueError("Invalid job id")
    return path


def write_report(folder: Path, report: Report) -> None:
    """Written beside the old one and then swapped in, so a stop part-way never leaves half a report."""
    path = folder / REPORT_FILE
    partial = path.with_suffix(".part")
    partial.write_text(report.model_dump_json(indent=2), "utf-8")
    partial.replace(path)


class JobStore:
    def __init__(self, data_dir: Path, db: Database | None = None, jobs_dir: Path | None = None) -> None:
        """``jobs_dir`` holds each job's files. It is separate when other computers need to reach them."""
        self.data_dir = data_dir
        self.jobs_dir = jobs_dir or data_dir / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.db = db or Database(data_dir)
        with self.db.write() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS jobs (job_id TEXT PRIMARY KEY, body TEXT NOT NULL)")

    # ---- directories
    def job_dir(self, job_id: str) -> Path:
        return job_folder(self.jobs_dir, job_id)

    def report_path(self, job_id: str) -> Path:
        return self.job_dir(job_id) / REPORT_FILE

    # ---- jobs
    def save(self, job: Job) -> Job:
        job.updated_at = utcnow()
        with self.db.write() as conn:
            conn.execute(
                "INSERT INTO jobs (job_id, body) VALUES (?, ?) "
                "ON CONFLICT(job_id) DO UPDATE SET body = excluded.body",
                (job.job_id, job.model_dump_json()),
            )
        return job

    def get(self, job_id: str) -> Job | None:
        with self.db.read() as conn:
            row = conn.execute("SELECT body FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return Job.model_validate_json(row[0]) if row else None

    def list_jobs(self) -> list[Job]:
        """All jobs. Linear scan is fine for v1; index the series column on PostgreSQL."""
        with self.db.read() as conn:
            rows = conn.execute("SELECT body FROM jobs").fetchall()
        return [Job.model_validate_json(r[0]) for r in rows]

    def set_status(self, job_id: str, status: JobStatus, error: str | None = None) -> Job:
        job = self.get(job_id)
        if job is None:
            raise KeyError(job_id)
        job.status = status
        job.error = error
        return self.save(job)

    def delete(self, job_id: str) -> None:
        """The job and everything kept for it: frames, review copy, report and sign-offs."""
        with self.db.write() as conn:
            conn.execute("DELETE FROM jobs WHERE job_id = ?", (job_id,))
        shutil.rmtree(self.job_dir(job_id), ignore_errors=True)

    def change_unpaid(self, job_id: str, **changes: object) -> bool:
        """Change a job only while it is awaiting payment. Read and write are one step, so nothing else gets between."""
        with self.db.write() as conn:
            row = conn.execute("SELECT body FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            job = Job.model_validate_json(row[0]) if row else None
            if job is None or job.status is not JobStatus.AWAITING_PAYMENT:
                return False
            job = job.model_copy(update={**changes, "updated_at": utcnow()})
            conn.execute("UPDATE jobs SET body = ? WHERE job_id = ?", (job.model_dump_json(), job_id))
        return True

    def queue(self, job_id: str, **changes: object) -> bool:
        """Move a job from awaiting payment to queued. Only one of two clicks at once can win."""
        return self.change_unpaid(job_id, status=JobStatus.QUEUED, **changes)

    # ---- reports
    def save_report(self, report: Report) -> None:
        write_report(self.job_dir(report.job_id), report)

    def load_report(self, job_id: str) -> Report | None:
        path = self.report_path(job_id)
        return Report.model_validate_json(path.read_text("utf-8")) if path.exists() else None
