"""Job persistence and per-job working directories."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

from .db import Database, SqliteDatabase, Transaction, Value
from .models import Job, JobStatus, Report, utcnow

REPORT_FILE = "report.json"
REVIEW_FILE = "review.json"  # the reviewer's decisions and sign-offs
JOBS = "jobs"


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


def _fields(job: Job) -> dict[str, Value]:
    """What jobs are looked up by."""
    return {"company_id": job.company_id or "", "series": job.series or "", "status": job.status.value,
            "footage_removed": job.footage_removed}


def _jobs(bodies: list[str]) -> list[Job]:
    return [Job.model_validate_json(body) for body in bodies]


class JobStore:
    def __init__(self, data_dir: Path, db: Database | None = None, jobs_dir: Path | None = None) -> None:
        """``jobs_dir`` holds each job's files. It is separate when other computers need to reach them."""
        self.data_dir = data_dir
        data_dir.mkdir(parents=True, exist_ok=True)  # not every database keeps anything here
        self.jobs_dir = jobs_dir or data_dir / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.db = db or SqliteDatabase(data_dir)

    # ---- directories
    def job_dir(self, job_id: str) -> Path:
        return job_folder(self.jobs_dir, job_id)

    def report_path(self, job_id: str) -> Path:
        return self.job_dir(job_id) / REPORT_FILE

    # ---- jobs
    def save(self, job: Job) -> Job:
        job.updated_at = utcnow()
        self.db.put(JOBS, job.job_id, job.model_dump_json(), **_fields(job))
        return job

    def get(self, job_id: str) -> Job | None:
        body = self.db.get(JOBS, job_id)
        return Job.model_validate_json(body) if body else None

    def with_status(self, *statuses: JobStatus) -> list[Job]:
        return [job for status in statuses for job in _jobs(self.db.find(JOBS, status=status.value))]

    def with_footage(self) -> list[Job]:
        """Scanned jobs whose video and pictures have not been removed yet."""
        return _jobs(self.db.find(JOBS, status=JobStatus.COMPLETE.value, footage_removed=False))

    def of_series(self, company_id: str, series: str) -> list[Job]:
        return _jobs(self.db.find(JOBS, company_id=company_id, series=series))

    def set_status(self, job_id: str, status: JobStatus, error: str | None = None) -> Job:
        job = self.update(job_id, lambda _: True, status=status, error=error)
        if job is None:
            raise KeyError(job_id)
        return job

    def update(self, job_id: str, allowed: Callable[[Job], bool], **changes: object) -> Job | None:
        """Change a job if ``allowed`` says so of what is saved. Reading and writing are one step, so nothing else gets
        between. The job as changed, or ``None`` when there is none or it was not allowed."""
        def work(t: Transaction) -> Job | None:
            body = t.get(JOBS, job_id)
            job = Job.model_validate_json(body) if body else None
            if job is None or not allowed(job):
                return None
            job = job.model_copy(update={**changes, "updated_at": utcnow()})
            t.put(JOBS, job_id, job.model_dump_json(), **_fields(job))
            return job

        return self.db.transaction(work)

    def delete(self, job_id: str) -> None:
        """The job and everything kept for it: frames, review copy, report and sign-offs."""
        self.db.delete(JOBS, job_id)
        shutil.rmtree(self.job_dir(job_id), ignore_errors=True)

    def change_unpaid(self, job_id: str, **changes: object) -> bool:
        """Change a job only while it is awaiting payment."""
        return self.update(job_id, lambda job: job.status is JobStatus.AWAITING_PAYMENT, **changes) is not None

    def queue(self, job_id: str, **changes: object) -> bool:
        """Move a job from awaiting payment to queued. Only one of two clicks at once can win."""
        return self.change_unpaid(job_id, status=JobStatus.QUEUED, queued_at=utcnow(), **changes)

    # ---- reports
    def save_report(self, report: Report) -> None:
        write_report(self.job_dir(report.job_id), report)

    def load_report(self, job_id: str) -> Report | None:
        path = self.report_path(job_id)
        return Report.model_validate_json(path.read_text("utf-8")) if path.exists() else None
