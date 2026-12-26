"""One scan as a folder: what to do is written into it, and the results come out in it.

The website writes the order. The scan then runs on the website's own machine, or on a computer started for it alone,
which needs the folder and the analysers and nothing else: no database and no accounts.

The website removes what the order added, and the programme itself, once the scan has ended.
"""

from __future__ import annotations

import logging
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from pydantic import BaseModel

from . import media
from .config import Settings
from .models import Job, QualityStatus, ReleaseRecord
from .pipeline import run_pipeline
from .providers.base import ProviderSet
from .storage import write_report

log = logging.getLogger(__name__)
ORDER_FILE = "order.json"
PHOTO_DIR = "release-photos"  # copies of the forms' photos, so the folder holds all the scan needs
FAILED_FILE = "scan-failed"  # the scan reached an error it reported; without this, a stopped scan can be run again
FRAMES_DIR = "frames"
PROXY_FILE = "proxy.mp4"
COPIES_AT_ONCE = 16  # each file written to a shared folder can take a moment, and there are many pictures


class WorkOrder(BaseModel):
    """Everything a scan is told. Settings that change the result travel with it, so two machines cannot disagree."""

    job_id: str
    title: str
    video: str  # file name inside the folder
    releases: list[ReleaseRecord]  # reference_image is a file name inside the folder
    series: str | None
    transmission_date: date | None
    own_brands: list[str]
    check_facts: bool
    quality_note: str | None
    provider_set: str
    music_vendor: str
    scene_threshold: float
    allow_public_figures: bool
    budget_usd: float
    keep_proxy: bool
    proxy_height: int


def write(folder: Path, job: Job, releases: list[ReleaseRecord], settings: Settings) -> None:
    """Put the order for ``job`` into its folder, which already holds the programme."""
    video = next(folder.glob("source.*"))
    photos = folder / PHOTO_DIR
    shutil.rmtree(photos, ignore_errors=True)
    photos.mkdir()
    listed = []
    for number, release in enumerate(releases):
        if release.reference_image:
            name = f"{PHOTO_DIR}/{number:04d}{Path(release.reference_image).suffix}"
            shutil.copyfile(release.reference_image, folder / name)
            release = release.model_copy(update={"reference_image": name})
        listed.append(release)
    low = job.quality is not None and job.quality.status is QualityStatus.LOW
    order = WorkOrder(
        job_id=job.job_id, title=job.title, video=video.name, releases=listed, series=job.series,
        transmission_date=job.transmission_date, own_brands=job.own_brands, check_facts=job.fact_check,
        quality_note=f"Upload quality: {job.quality.message}" if job.quality is not None and low else None,
        provider_set=settings.provider_set, music_vendor=settings.music_vendor,
        scene_threshold=settings.scene_threshold, allow_public_figures=settings.allow_public_figure_recognition,
        budget_usd=settings.budget_usd_per_45_min, keep_proxy=settings.keep_proxy,
        proxy_height=settings.proxy_height,
    )
    (folder / FAILED_FILE).unlink(missing_ok=True)
    (folder / ORDER_FILE).write_text(order.model_dump_json(), "utf-8")


def read(folder: Path) -> WorkOrder:
    return WorkOrder.model_validate_json((folder / ORDER_FILE).read_text("utf-8"))


def clear(folder: Path) -> None:
    """Remove what the order added: it names contributors and holds copies of their photos."""
    (folder / ORDER_FILE).unlink(missing_ok=True)
    (folder / FAILED_FILE).unlink(missing_ok=True)
    shutil.rmtree(folder / PHOTO_DIR, ignore_errors=True)


def _review_copy(order: WorkOrder, video: Path, work: Path) -> None:
    try:
        media.make_proxy(video, work / PROXY_FILE, order.proxy_height)
    except media.MediaError:  # the review falls back to stills; the job still succeeds
        log.exception("job %s: review copy could not be made", order.job_id)


def _publish(work: Path, folder: Path) -> None:
    """Copy what the website shows from the working directory into the job's folder.

    Only the contents are copied: a shared folder need not accept file times or permissions.
    """
    target = folder / FRAMES_DIR
    shutil.rmtree(target, ignore_errors=True)  # from an attempt that stopped part-way
    target.mkdir()
    with ThreadPoolExecutor(max_workers=COPIES_AT_ONCE, thread_name_prefix="publish") as pool:
        list(pool.map(lambda picture: shutil.copyfile(picture, target / picture.name),
                      (work / FRAMES_DIR).iterdir()))  # list() raises the first copy that failed
    if (work / PROXY_FILE).is_file():
        shutil.copyfile(work / PROXY_FILE, folder / PROXY_FILE)


def run(folder: Path, providers: ProviderSet, work: Path) -> None:
    """Carry out the order in ``folder``, working in ``work`` (which may be the folder itself).

    The review copy of the programme is made while the analysis runs. The report is written last, so a folder with a
    report in it has everything.
    """
    order = read(folder)
    video = folder / order.video
    releases = [r.model_copy(update={"reference_image": str(folder / r.reference_image)}) if r.reference_image else r
                for r in order.releases]
    # Leaving this block waits for the review copy, so nothing is still writing when a failed scan is removed.
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="review-copy") as beside:
        copying = beside.submit(_review_copy, order, video, work) if order.keep_proxy else None
        report = run_pipeline(
            job_id=order.job_id, title=order.title, video=video, work_dir=work, releases=releases,
            providers=providers, scene_threshold=order.scene_threshold,
            allow_public_figures=order.allow_public_figures, budget_usd=order.budget_usd, series=order.series,
            transmission_date=order.transmission_date, own_brands=order.own_brands, check_facts=order.check_facts,
        )
        if order.quality_note:
            report.notices.append(order.quality_note)
        if copying is not None:
            copying.result()
    if work != folder:
        _publish(work, folder)
    write_report(folder, report)
