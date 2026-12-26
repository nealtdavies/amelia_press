"""Running scans in the background, companies taking turns, and picking them up again after the server has stopped.

A scan runs either on this machine, with analysers of its own, or on a computer started for it alone (a Cloud Run
job), which this process then watches. As many run together as the settings allow.

One server process per data folder. The first to start takes a lock on the folder, and only it picks up scans that
were left behind, so two processes never run the same one.
"""

from __future__ import annotations

import asyncio
import fcntl
import logging
import shutil
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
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
POLL_S = 15.0  # how often a scan's own computer is asked whether it has finished
MAX_POLL_S = 300.0  # and how rarely, while it cannot be asked
RESULT_WAIT_S = 5.0  # a shared folder can take a moment to show what another computer wrote
RESULT_CHECKS = 12


class ScanFailed(RuntimeError):
    """A scan's own computer finished without a report."""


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
        self._stopping = threading.Event()
        self._idle: SimpleQueue[ProviderSet] = SimpleQueue()
        self._waiting = FairQueue()
        self._worker = ThreadPoolExecutor(max_workers=settings.scans_at_once, thread_name_prefix="scan")
        self._folder_lock: IO[str] | None = None

    async def process(self, job_id: str) -> None:
        """Queue a scan. When it runs on this machine, wait until a turn has been run.

        A scan on a computer of its own is not waited for: it takes as long as the scan does, and whatever asked
        for it (and a server that is stopping) would be held all that time.
        """
        turn = self._submit(job_id)
        if self._cloud is None:
            await asyncio.wrap_future(turn)

    def ahead_of(self, job_id: str) -> int | None:
        """How many waiting scans will start before this one, or ``None`` when it is not waiting."""
        return self._waiting.ahead_of(job_id)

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

    # ---- after a stop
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
        """Queue again every scan that was waiting or running when the server last stopped."""
        if not self._take_folder():
            log.warning("another server process is using %s; unfinished scans are left to it", self._store.data_dir)
            return
        for job in self._store.list_jobs():
            if job.status not in UNFINISHED:
                continue
            if self._has_computer(job):  # it may still be running: watch it, never start a second one
                self._submit(job.job_id)
            elif not any(self._store.job_dir(job.job_id).glob("source.*")):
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
        self._stopping.set()
        self._worker.shutdown(wait=False, cancel_futures=True)
        if self._folder_lock is not None:
            self._folder_lock.close()  # releases the lock
            self._folder_lock = None

    # ---- one scan
    def releases_of(self, job: Job) -> list[ReleaseRecord]:
        """The release forms that apply to a job, as they are now."""
        if job.episode_id is not None:
            project, episode = self._projects.episode(job.episode_id, job.company_id)
            return self._projects.releases_for(project.project_id, episode.episode_id)
        release_files = sorted(self._store.job_dir(job.job_id).glob("releases.*"))
        return parse_releases(release_files[0]) if release_files else []

    def _fail(self, job: Job) -> None:
        """Mark the scan failed, remove the customer's material and give back a free test."""
        if self._settings.delete_source_after_processing:
            shutil.rmtree(self._store.job_dir(job.job_id), ignore_errors=True)
        self._store.set_status(job.job_id, JobStatus.FAILED, error=FAILED_MESSAGE)
        if job.free_test:
            self._accounts.return_free_test(job.job_id)

    def _has_computer(self, job: Job) -> bool:
        """Whether a computer of its own was started for this job and has not yet been seen to finish."""
        return self._cloud is not None and job.status is JobStatus.PROCESSING and job.execution is not None

    def _scan(self, job_id: str) -> None:
        job = self._store.get(job_id)
        if job is None:  # deleted while it waited
            return
        watching = self._has_computer(job)
        if not watching:
            job.status, job.error, job.execution, job.attempts = JobStatus.PROCESSING, None, None, job.attempts + 1
            self._store.save(job)
        work = self._store.job_dir(job_id)
        try:
            if not watching:
                work_order.write(work, job, self.releases_of(job), self._settings)
            if self._cloud is None:
                with self._analysers() as providers:
                    work_order.run(work, providers, work)
            elif not self._on_own_computer(self._cloud, job):
                return  # this server is stopping; the computer carries on and is watched again at the next start
            work_order.clear(work)
            if self._settings.delete_source_after_processing:
                for source in work.glob("source.*"):
                    source.unlink(missing_ok=True)  # masters are large; frames suffice for the report
                (work / "audio.wav").unlink(missing_ok=True)  # only the scan listens to it
            done = self._store.set_status(job_id, JobStatus.COMPLETE)
            done.footage_until = retention.deadline(done, utcnow())
            self._store.save(done)
        except Exception:  # noqa: BLE001 - job boundary: the detail goes to the log, not to the customer
            log.exception("job %s failed", job_id)
            self._fail(job)

    # ---- a scan on its own computer
    def _on_own_computer(self, cloud: CloudRunJob, job: Job) -> bool:
        """Start a computer for the job, or watch the one it has, until the report is there.

        A computer that fails without saying why is replaced, up to the same number of attempts as a scan on this
        machine. One that says it succeeded is never replaced: that would pay for the same scan again. ``False`` when
        this server is stopping first.
        """
        folder = self._store.job_dir(job.job_id)
        while True:
            if job.execution is None:
                job.execution = cloud.start(job.job_id)
                self._store.save(job)  # kept at once, so a restart never starts and pays for a second one
            outcome = self._wait_for(cloud, job.execution)
            if outcome is None or not self._report_arrived(job.job_id, outcome):
                return False
            if self._store.load_report(job.job_id) is not None:
                return True
            reported = (folder / work_order.FAILED_FILE).exists()
            if outcome is Outcome.SUCCEEDED or reported or job.attempts >= MAX_ATTEMPTS:
                raise ScanFailed(f"{job.execution} finished without a report")
            log.warning("job %s: its computer stopped without finishing; starting another", job.job_id)
            job.execution, job.attempts = None, job.attempts + 1
            self._store.save(job)

    def _wait_for(self, cloud: CloudRunJob, execution: str) -> Outcome | None:
        """How the execution ended, or ``None`` when this server is stopping. Not being able to ask is not an end."""
        delay = POLL_S
        while not self._stopping.wait(delay):
            try:
                outcome = cloud.outcome(execution)
            except CloudRunError as exc:
                log.warning("could not ask about %s: %s", execution, exc)
                delay = min(delay * 2, MAX_POLL_S)
                continue
            delay = POLL_S
            if outcome is not Outcome.RUNNING:
                return outcome
        return None

    def _report_arrived(self, job_id: str, outcome: Outcome) -> bool:
        """After a success, allow the report a moment to appear. ``False`` when this server is stopping."""
        if outcome is not Outcome.SUCCEEDED:
            return True
        for _ in range(RESULT_CHECKS):
            if self._store.report_path(job_id).exists():
                break
            if self._stopping.wait(RESULT_WAIT_S):
                return False
        return True
