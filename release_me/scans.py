"""Running scans, with companies taking turns.

A scan runs either on this machine, with analysers of its own, or on a computer started for it alone (a Cloud Run
job). As many run together as the settings allow.

On this machine, scans run in the background and are picked up again after the server has stopped. One server process
per data folder: the first to start takes a lock on the folder, and only it picks up what was left behind, so two
processes never run the same one.

On computers of their own, nothing waits. ``tick`` looks at what the database says, finishes the scans that have
ended and starts those waiting. It is called when a scan is paid for, while someone watches one, and every minute
(``housekeeping.py``), so it works on a website that sleeps between visits.
"""

from __future__ import annotations

import asyncio
import fcntl
import logging
import shutil
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from queue import Empty, SimpleQueue
from typing import IO

from . import retention, work_order
from .accounts import AccountStore
from .cloud_run import CloudRunError, CloudRunJob, Outcome
from .config import Settings
from .fair_queue import FairQueue
from .models import Job, JobStatus, ReleaseRecord, utcnow
from .projects import ProjectStore
from .providers.base import ProviderSet
from .releases import parse_releases
from .storage import JobStore

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 2  # a scan that stops the server twice is not tried a third time, and not paid for again
FAILED_MESSAGE = "The scan did not finish. Please upload the programme again."
UNFINISHED = (JobStatus.QUEUED, JobStatus.PROCESSING)
START_GRACE = timedelta(minutes=5)  # how long a start may take to be noted before the computer is given up on
RESULT_GRACE = timedelta(minutes=2)  # a shared folder can take a moment to show what another computer wrote
NUDGE_S = 15.0  # the most often someone watching a scan causes a look at it


class ScanRunner:
    def __init__(self, settings: Settings, store: JobStore, accounts: AccountStore, projects: ProjectStore,
                 build: Callable[[], ProviderSet], cloud: CloudRunJob | None = None) -> None:
        self._settings = settings
        self._store = store
        self._accounts = accounts
        self._projects = projects
        # Analysers keep notes about the scan in hand (what to black out, what was used), so scans that run together
        # never share them. They are built when first needed and then kept. Scans still waiting stay "queued" and
        # hold no web-server thread.
        self._build = build
        self._cloud = cloud
        self._idle: SimpleQueue[ProviderSet] = SimpleQueue()
        self._waiting = FairQueue()
        self._worker = ThreadPoolExecutor(max_workers=settings.scans_at_once, thread_name_prefix="scan")
        self._folder_lock: IO[str] | None = None
        self._ticking = threading.Lock()  # one look at the computers at a time
        self._nudged = 0.0

    def start(self, job_id: str, later: Callable[[Callable[[str], object], str], object]) -> None:
        """A scan has been paid for. ``later`` runs something after the reply has been sent."""
        if self._cloud is None:
            later(self.process, job_id)
        else:
            self.tick()  # now, while the request is being answered: a sleeping website does nothing afterwards

    def ahead_of(self, job_id: str) -> int | None:
        """How many waiting scans will start before this one, or ``None`` when it is not waiting."""
        if self._cloud is None:
            return self._waiting.ahead_of(job_id)
        return self._line(self._store.with_status(JobStatus.PROCESSING)).ahead_of(job_id)

    # ---- on this machine
    async def process(self, job_id: str) -> None:
        """Queue a scan and wait until a turn has been run."""
        await asyncio.wrap_future(self._submit(job_id))

    def _submit(self, job_id: str) -> Future[None]:
        job = self._store.get(job_id)
        self._waiting.add((job.company_id if job else None) or "", job_id)
        return self._worker.submit(self._run_next)  # one turn for each scan added

    def _run_next(self) -> None:
        job_id = self._waiting.take()
        if job_id is not None:
            self._scan(job_id)

    @contextmanager
    def _analysers(self) -> Iterator[ProviderSet]:
        try:
            providers = self._idle.get_nowait()
        except Empty:
            providers = self._build()
        try:
            yield providers
        finally:
            self._idle.put(providers)

    def _take_folder(self) -> bool:
        handle = (self._store.data_dir / "scans.lock").open("a")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._folder_lock = handle
        return True

    def resume(self) -> None:
        """Queue again every scan that was waiting or running when the server last stopped. Scans on computers of
        their own carried on without the server, and ``tick`` finds them."""
        if self._cloud is not None:
            return
        if not self._take_folder():
            log.warning("another server process is using %s; unfinished scans are left to it", self._store.data_dir)
            return
        for job in self._store.with_status(*UNFINISHED):
            if not any(self._store.job_dir(job.job_id).glob("source.*")):
                # The master is removed only after the report is saved, so with a report the scan had finished.
                if self._store.load_report(job.job_id) is not None:
                    self._store.set_status(job.job_id, JobStatus.COMPLETE)
                else:
                    log.error("job %s cannot be run again: its programme file is gone", job.job_id)
                    self._fail(job)
            elif job.attempts >= MAX_ATTEMPTS:
                log.error("job %s stopped the server %d times; not running it again", job.job_id, job.attempts)
                self._fail(job)
            else:
                log.info("job %s was interrupted; running it again", job.job_id)
                self._submit(job.job_id)

    def close(self) -> None:
        """Start nothing new. Scans still waiting stay queued and are picked up at the next start."""
        self._worker.shutdown(wait=False, cancel_futures=True)
        if self._folder_lock is not None:
            self._folder_lock.close()  # releases the lock
            self._folder_lock = None

    def _scan(self, job_id: str) -> None:
        job = self._store.get(job_id)
        if job is None:  # deleted while it waited
            return
        job.status, job.error, job.execution, job.attempts = JobStatus.PROCESSING, None, None, job.attempts + 1
        self._store.save(job)
        work = self._store.job_dir(job_id)
        try:
            work_order.write(work, job, self.releases_of(job), self._settings)
            with self._analysers() as providers:
                work_order.run(work, providers, work)
            self._finish(job)
        except Exception:  # noqa: BLE001 - job boundary: the detail goes to the log, not to the customer
            log.exception("job %s failed", job_id)
            self._fail(job)

    # ---- either way
    def releases_of(self, job: Job) -> list[ReleaseRecord]:
        """The release forms that apply to a job, as they are now."""
        if job.episode_id is not None:
            project, episode = self._projects.episode(job.episode_id, job.company_id)
            return self._projects.releases_for(project.project_id, episode.episode_id)
        release_files = sorted(self._store.job_dir(job.job_id).glob("releases.*"))
        return parse_releases(release_files[0]) if release_files else []

    def _finish(self, job: Job) -> None:
        """The report is there: remove what only the scan needed and start the clock on the footage."""
        work = self._store.job_dir(job.job_id)
        work_order.clear(work)
        if self._settings.delete_source_after_processing:
            for source in work.glob("source.*"):
                source.unlink(missing_ok=True)  # masters are large; frames suffice for the report
            (work / "audio.wav").unlink(missing_ok=True)  # only the scan listens to it
        self._store.update(job.job_id, lambda saved: saved.status is JobStatus.PROCESSING, status=JobStatus.COMPLETE,
                           footage_until=retention.deadline(job, utcnow()))

    def _fail(self, job: Job) -> None:
        """Mark the scan failed, remove the customer's material and give back a free test."""
        if self._settings.delete_source_after_processing:
            shutil.rmtree(self._store.job_dir(job.job_id), ignore_errors=True)
        self._store.set_status(job.job_id, JobStatus.FAILED, error=FAILED_MESSAGE)
        if job.free_test:
            self._accounts.return_free_test(job.job_id)

    # ---- on computers of their own
    def nudge(self) -> None:
        """Someone is watching a scan: look now, so they need not wait for the minute to come round."""
        if self._cloud is None or self._ticking.locked() or time.monotonic() - self._nudged < NUDGE_S:
            return
        self._nudged = time.monotonic()
        self.tick()

    def tick(self) -> None:
        """Finish the scans whose computers have ended, then start waiting ones up to the limit. A scan that cannot be
        dealt with is logged and left for next time; it does not stop the others."""
        if self._cloud is None:
            return
        with self._ticking:
            running: list[Job] = []
            for job in self._store.with_status(JobStatus.PROCESSING):
                try:
                    if self._still_running(self._cloud, job):
                        running.append(job)
                except Exception:  # noqa: BLE001 - logged and looked at again next time
                    log.exception("job %s could not be looked at", job.job_id)
                    running.append(job)
            line, started = self._line(running), len(running)
            while started < self._settings.scans_at_once and (job_id := line.take()) is not None:
                started += self._start_computer(self._cloud, job_id)

    def _line(self, running: list[Job]) -> FairQueue:
        """The waiting scans in turn: companies with the fewest running go first, each in the order it paid."""
        busy = Counter(job.company_id or "" for job in running)
        line = FairQueue()
        for job in sorted(self._store.with_status(JobStatus.QUEUED),
                          key=lambda job: (busy[job.company_id or ""], job.queued_at or job.created_at)):
            line.add(job.company_id or "", job.job_id)
        return line

    def _start_computer(self, cloud: CloudRunJob, job_id: str) -> bool:
        """Claim the job, then ask for its computer. Claiming first means it is never asked for twice."""
        waiting = self._store.get(job_id)
        if waiting is None:
            return False
        job = self._store.update(
            job_id, lambda saved: saved.status is JobStatus.QUEUED, status=JobStatus.PROCESSING, error=None,
            execution=None, attempts=waiting.attempts + 1, started_at=utcnow(), ended_at=None)
        if job is None:
            return False
        try:
            work_order.write(self._store.job_dir(job_id), job, self.releases_of(job), self._settings)
            execution = cloud.start(job_id)
        except Exception:  # noqa: BLE001 - job boundary: the detail goes to the log, not to the customer
            log.exception("job %s could not be started", job_id)
            self._fail(job)
            return False
        self._store.update(job_id, lambda saved: saved.status is JobStatus.PROCESSING, execution=execution)
        return True

    def _still_running(self, cloud: CloudRunJob, job: Job) -> bool:
        """Deal with one scan that has a computer. ``False`` once it has finished, failed or gone back to wait."""
        if self._store.report_path(job.job_id).exists():  # written last, so the scan has all its results
            self._finish(job)
            return False
        now = utcnow()
        if job.execution is None:  # the server stopped between claiming the job and noting its computer
            if job.started_at is not None and now - job.started_at < START_GRACE:
                return True
            return self._try_again(job, "its computer was never noted")
        try:
            outcome = cloud.outcome(job.execution)
        except CloudRunError as exc:  # not being able to ask is not an end
            log.warning("could not ask about %s: %s", job.execution, exc)
            return True
        if outcome is Outcome.RUNNING:
            return True
        if job.ended_at is None:
            self._store.update(job.job_id, lambda saved: saved.status is JobStatus.PROCESSING, ended_at=now)
            return True
        if now - job.ended_at < RESULT_GRACE:
            return True
        # One that says it succeeded, or that reported its own error, is never replaced: that would pay again.
        if outcome is Outcome.SUCCEEDED or (self._store.job_dir(job.job_id) / work_order.FAILED_FILE).exists():
            log.error("job %s: %s finished without a report", job.job_id, job.execution)
            self._fail(job)
            return False
        return self._try_again(job, "its computer stopped without finishing")

    def _try_again(self, job: Job, why: str) -> bool:
        """Back into the line for another computer, up to the same number of attempts as on this machine."""
        if job.attempts >= MAX_ATTEMPTS:
            log.error("job %s: %s, %d times; not running it again", job.job_id, why, job.attempts)
            self._fail(job)
        else:
            log.warning("job %s: %s; starting another", job.job_id, why)
            self._store.update(job.job_id, lambda saved: saved.status is JobStatus.PROCESSING,
                               status=JobStatus.QUEUED, execution=None)
        return False
