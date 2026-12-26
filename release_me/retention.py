"""Footage is kept only for a short time.

The uploaded video is removed as soon as it has been scanned. What is made from it (the review copy and the still
pictures) goes 1 to 3 days after the scan, as the project is set. The written report, the decisions and the sign-offs
stay until the episode is deleted. An upload that is never started goes after a day.

This module decides what is due and removes it. It runs when the website starts and every few minutes after that, and
the pages treat footage that is due as already gone, so nothing is shown late if a sweep is. A bucket used in the cloud
also needs Google's soft delete switched off, or deleted files stay recoverable (README).
"""

from __future__ import annotations

import logging
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .models import Job, JobStatus, utcnow
from .storage import REPORT_FILE, REVIEW_FILE, JobStore

log = logging.getLogger(__name__)

UNSTARTED_HOURS = 24  # an upload nobody has started (or paid for)
SWEEP_S = 600.0
# What stays in a job's folder at the deadline: the written records. Everything else goes, so that a picture or sound
# file added by a later change to the scan is deleted without anyone having to remember to list it here.
# releases.*: a list of releases uploaded with a one-off scan. .review-*.tmp: a decision being saved at this moment.
KEPT = (REPORT_FILE, REVIEW_FILE, "releases.*", ".review-*.tmp")
SHOWN_IN = ZoneInfo("Europe/London")


def deadline(job: Job, finished: datetime) -> datetime:
    return finished + timedelta(days=job.footage_days)


def footage_gone(job: Job, now: datetime | None = None) -> bool:
    """Removed already, or due to be: either way it is not shown."""
    return job.footage_removed or (job.footage_until is not None and (now or utcnow()) >= job.footage_until)


def when_words(moment: datetime) -> str:
    local = moment.astimezone(SHOWN_IN)
    return f"{local:%A} {local.day} {local:%B} at {local:%H:%M} (UK time)"


def footage_note(job: Job) -> str | None:
    """What to tell the reviewer about this job's footage, if there is anything to tell."""
    if job.footage_until is None:
        return None
    if footage_gone(job):
        return (f"The video and pictures were deleted on {when_words(job.footage_until)}. "
                "The report, decisions and sign-offs are kept.")
    return (f"The video and pictures will be deleted on {when_words(job.footage_until)}. "
            "Finish the review and download the PDF before then to keep the pictures.")


def remove_footage(folder: Path) -> None:
    """Raises if something cannot be removed, so the job is not marked as done and is tried again."""
    if not folder.is_dir():
        return
    for path in folder.iterdir():
        if any(path.match(pattern) for pattern in KEPT):
            continue
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)


def sweep(store: JobStore, now: datetime | None = None) -> None:
    """Remove everything that is due. One job that cannot be dealt with does not stop the others."""
    now = now or utcnow()
    for job in store.list_jobs():
        try:
            if job.status is JobStatus.AWAITING_PAYMENT:
                _expire_unstarted(store, job, now)
            elif job.status is JobStatus.COMPLETE and not job.footage_removed:
                _expire_footage(store, job, now)
        except Exception:  # noqa: BLE001 - logged and tried again at the next sweep
            log.exception("job %s: its footage could not be dealt with", job.job_id)


def _expire_unstarted(store: JobStore, job: Job, now: datetime) -> None:
    if now - job.created_at < timedelta(hours=UNSTARTED_HOURS):
        return
    # Taken out of "awaiting payment" first, in one step, so it cannot be started while it is being removed.
    if store.change_unpaid(job.job_id, status=JobStatus.FAILED):
        log.info("job %s was never started; removing the upload", job.job_id)
        store.delete(job.job_id)


def _expire_footage(store: JobStore, job: Job, now: datetime) -> None:
    if job.footage_until is None:  # a scan that finished without a date: it gets one now, never kept for good
        job.footage_until = deadline(job, now)
        store.save(job)
    elif now >= job.footage_until:
        remove_footage(store.job_dir(job.job_id))
        job.footage_removed = True
        store.save(job)
        log.info("job %s: footage removed", job.job_id)
