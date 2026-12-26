"""Running scans in the background, companies taking turns, and picking them up again after the server has stopped.

As many run together as the settings allow, each with analysers of its own. The review copy of the programme is made
while the analysis runs.

One server process per data folder. The first to start takes a lock on the folder, and only it picks up scans that
were left behind, so two processes never run the same one.
"""

from __future__ import annotations

import asyncio
import fcntl
import logging
import shutil
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from queue import Empty, SimpleQueue
from typing import IO

from . import media
from .accounts import AccountStore
from .config import Settings
from .fair_queue import FairQueue
from .models import Job, JobStatus, QualityStatus, ReleaseRecord
from .pipeline import run_pipeline
from .projects import ProjectStore
from .providers.base import ProviderSet
from .releases import parse_releases
from .storage import JobStore

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 2  # a scan that stops the server twice is not tried a third time, and not paid for again
FAILED_MESSAGE = "The scan did not finish. Please upload the programme again."
UNFINISHED = (JobStatus.QUEUED, JobStatus.PROCESSING)


class ScanRunner:
    def __init__(self, settings: Settings, store: JobStore, accounts: AccountStore, projects: ProjectStore,
                 build: Callable[[], ProviderSet]) -> None:
        self._settings = settings
        self._store = store
        self._accounts = accounts
        self._projects = projects
        # Analysers keep notes about the scan in hand (what to black out, what was used), so scans that run together
        # never share them. They are built when first needed and then kept. Scans still waiting stay "queued" and
        # hold no web-server thread.
        self._build = build
        self._idle: SimpleQueue[ProviderSet] = SimpleQueue()
        self._waiting = FairQueue()
        self._worker = ThreadPoolExecutor(max_workers=settings.scans_at_once, thread_name_prefix="scan")
        self._folder_lock: IO[str] | None = None

    async def process(self, job_id: str) -> None:
        """Queue a scan and wait until a turn has been run."""
        await asyncio.wrap_future(self._submit(job_id))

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

    def _review_copy(self, job_id: str, video: Path, work: Path) -> None:
        try:
            media.make_proxy(video, work / "proxy.mp4", self._settings.proxy_height)
        except media.MediaError:  # the review falls back to stills; the job still succeeds
            log.exception("job %s: review copy could not be made", job_id)

    def _scan(self, job_id: str) -> None:
        job = self._store.get(job_id)
        if job is None:  # deleted while it waited
            return
        job.status, job.error, job.attempts = JobStatus.PROCESSING, None, job.attempts + 1
        self._store.save(job)
        settings, work = self._settings, self._store.job_dir(job_id)
        try:
            releases = self.releases_of(job)
            video = next(work.glob("source.*"))
            # Leaving this block waits for the review copy, so nothing is still writing when a failed scan is removed.
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="review-copy") as beside:
                copying = beside.submit(self._review_copy, job_id, video, work) if settings.keep_proxy else None
                with self._analysers() as providers:
                    report = run_pipeline(
                        job_id=job_id, title=job.title, video=video, work_dir=work,
                        releases=releases, providers=providers,
                        scene_threshold=settings.scene_threshold,
                        allow_public_figures=settings.allow_public_figure_recognition,
                        budget_usd=settings.budget_usd_per_45_min,
                        series=job.series, transmission_date=job.transmission_date, own_brands=job.own_brands,
                        check_facts=job.fact_check,
                    )
                if job.quality is not None and job.quality.status is QualityStatus.LOW:
                    report.notices.append(f"Upload quality: {job.quality.message}")
                self._store.save_report(report)
                if copying is not None:
                    copying.result()
            if settings.delete_source_after_processing:
                video.unlink(missing_ok=True)  # masters are large; frames suffice for the report
                (work / "audio.wav").unlink(missing_ok=True)  # only the scan listens to it
            self._store.set_status(job_id, JobStatus.COMPLETE)
        except Exception:  # noqa: BLE001 - job boundary: the detail goes to the log, not to the customer
            log.exception("job %s failed", job_id)
            self._fail(job)
