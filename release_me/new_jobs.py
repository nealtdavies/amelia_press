"""Turning an uploaded programme into a priced job, however the file arrived."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from fastapi import HTTPException

from . import media
from .accounts import AccountError, AccountStore, User
from .billing import scan_price_pence
from .config import Settings
from .intake import IntakeError, assess_quality, check_duration
from .models import DEFAULT_FOOTAGE_DAYS, Job, JobStatus
from .projects import Episode, Project, ProjectStore
from .storage import JobStore


@dataclass(frozen=True)
class Slot:
    """An episode that can take a programme, and the upload it would replace."""

    project: Project
    episode: Episode
    earlier: Job | None


class NewJobs:
    def __init__(self, settings: Settings, store: JobStore, accounts: AccountStore, projects: ProjectStore) -> None:
        self._settings = settings
        self._store = store
        self._accounts = accounts
        self._projects = projects

    def price(self, duration_s: float, fact_check: bool = False) -> int:
        return scan_price_pence(self._settings, duration_s, fact_check)

    def slot(self, user: User, episode_id: str) -> Slot:
        """The company's episode, if it has no scan yet: a finished or running one is never replaced."""
        project, episode = self._projects.episode(episode_id, user.company_id)
        earlier = self._store.get(episode.job_id) if episode.job_id else None
        if earlier and earlier.status not in (JobStatus.AWAITING_PAYMENT, JobStatus.FAILED):
            raise HTTPException(409, "This episode already has a scan. Add another episode for a new version.")
        return Slot(project, episode, earlier)

    def probe(self, source: Path) -> media.MediaInfo:
        """What the file is, refusing one that is not a programme this service takes."""
        try:
            info = media.probe(source)
            check_duration(info, self._settings.max_duration_s)
        except IntakeError as exc:
            raise HTTPException(422, str(exc)) from exc
        except media.MediaError as exc:
            raise HTTPException(422, f"Video could not be read: {exc}") from exc
        return info

    def add(self, user: User, job_id: str, source: Path, info: media.MediaInfo, *, filename: str,
            slot: Slot | None = None, title: str = "", series: str | None = None, tx_date: date | None = None,
            own_brands: list[str] | None = None) -> Job:
        """Price the upload and keep it, awaiting payment. ``slot`` gives an episode's job its name and settings."""
        free = (0 < info.duration_s <= self._settings.free_test_minutes * 60
                and self._accounts.free_test_available(user))
        job = Job(
            job_id=job_id, title=slot.episode.title if slot else title,
            status=JobStatus.AWAITING_PAYMENT, video_filename=Path(filename).name,
            duration_s=info.duration_s, quote_pence=0 if free else self.price(info.duration_s), free_test=free,
            fact_check=False,  # an extra, chosen at checkout
            quality=assess_quality(info, source.stat().st_size, self._settings.min_bitrate_mbps,
                                   self._settings.recommended_bitrate_mbps),
            currency=self._settings.currency, company_id=user.company_id,
            episode_id=slot.episode.episode_id if slot else None,
            series=slot.project.name if slot else series,
            transmission_date=slot.episode.transmission_date if slot else tx_date,
            own_brands=slot.project.own_brands if slot else own_brands or [],
            footage_days=slot.project.footage_days if slot else DEFAULT_FOOTAGE_DAYS,
        )
        self._store.save(job)
        if slot is not None:
            try:
                self._projects.attach_job(slot.episode.episode_id, slot.episode.job_id, job_id)
            except AccountError:
                self._store.delete(job_id)
                raise
            if slot.earlier:
                self._store.delete(slot.earlier.job_id)
        return job
