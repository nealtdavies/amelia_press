"""HTTP API. The pages people use are in ``site.py``, signing in is in ``auth.py``.

Run locally:  uvicorn release_me.api:app --reload
"""

from __future__ import annotations

import asyncio
import shutil
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager, suppress
from datetime import date
from pathlib import Path
from typing import Annotated

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, Response

from . import auth, legal, media, retention
from .accounts import AccountError, AccountStore, User
from .auth import Member
from .billing import CheckoutResult, get_billing_gateway, price_text, scan_price_pence
from .cloud_run import CloudRunJob
from .config import ALLOWED_RELEASE_EXTENSIONS, ALLOWED_VIDEO_EXTENSIONS, Settings
from .db import Database
from .intake import IntakeError, assess_quality, check_duration
from .listing import ScanLevels
from .models import DEFAULT_FOOTAGE_DAYS, Job, JobStatus, ReleaseRecord, Report, utcnow
from .pages import install_assets
from .pdf import PdfUnavailable, render_pdf
from .projects import ProjectStore
from .providers import OUTSIDE_EUROPE_NOTICE, get_provider_set
from .providers.vertex import server_account_token
from .redaction import RedactionList, build_redaction_list, to_csv
from .releases import ReleaseParseError, parse_releases
from .retention import footage_gone, footage_note
from .report import render_html, render_series_html
from .review import (
    DecisionRequest,
    MergeRequest,
    NameRequest,
    ReopenRequest,
    Reviewer,
    ReviewerInput,
    ReviewError,
    ReviewState,
    ReviewStore,
    SignOffRequest,
    UnmergeRequest,
    UnnameRequest,
)
from .providers.base import ProviderSet
from .scans import ScanRunner
from .series import SeriesReport, build_series_report
from .shots import crop_frame, frame_path
from .site import site_router
from .storage import JobStore
from .uploads import MAX_FORM_BYTES, extension, save_upload

CLOSE_UP_CACHE = "private, max-age=3600"  # the viewer's own browser only; the frame behind it never changes
Share = Annotated[float, Query(ge=0, le=1)]
Size = Annotated[float, Query(gt=0, le=1)]


@contextmanager
def _review_errors_as_http() -> Iterator[None]:
    """Turn a refused review action into the HTTP status it carries."""
    try:
        yield
    except ReviewError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    db = Database(settings.data_dir)
    store = JobStore(settings.data_dir, db, settings.jobs_dir)
    accounts = AccountStore(db)
    projects = ProjectStore(db, settings.data_dir)

    def _levels_of(job_id: str) -> ScanLevels:
        job = store.get(job_id)
        return projects.levels_for_episode(job.episode_id if job else None)

    reviews = ReviewStore(store, _levels_of)
    billing = get_billing_gateway(settings)
    show_cost = settings.auth_mode == "dev"  # what a scan costs us to run is not the customer's business

    def analysers() -> ProviderSet:
        return get_provider_set(settings.provider_set, settings.face_model_dir, settings.music_vendor)

    providers = analysers()  # the website's own: it reads forms, and says what is on offer
    cloud = CloudRunJob(settings.cloud_run_job, server_account_token()) if settings.cloud_run_job else None
    scans = ScanRunner(settings, store, accounts, projects, analysers, cloud)

    async def _sweep_footage() -> None:
        """Delete whatever has reached the end of its time, now and then every few minutes (retention.py)."""
        while True:
            await run_in_threadpool(retention.sweep, store)
            await asyncio.sleep(retention.SWEEP_S)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        scans.resume()
        sweeping = asyncio.create_task(_sweep_footage())
        try:
            yield
        finally:
            sweeping.cancel()
            with suppress(asyncio.CancelledError):
                await sweeping
            scans.close()

    # The generated API pages are for developers: they would list every route to anyone who found them.
    app = FastAPI(title="Release Me", version="0.5.0", lifespan=lifespan,
                  openapi_url="/openapi.json" if settings.auth_mode == "dev" else None)
    install_assets(app)
    outside_europe = OUTSIDE_EUROPE_NOTICE in providers.notices
    documents = legal.Legal(settings, fact_checking=providers.facts is not None, outside_europe=outside_europe)
    acceptances = legal.AcceptanceStore(db)
    app.state.legal, app.state.acceptances = documents, acceptances
    auth.install(app, settings, accounts, fact_checking=providers.facts is not None, outside_europe=outside_europe)
    legal.check(settings)  # after the sign-in settings, which matter more
    app.include_router(legal.router(settings, accounts, documents, acceptances))
    app.include_router(site_router(settings, store, accounts, projects, reviews, providers, scans.ahead_of,
                                   documents, acceptances))

    def _job_or_404(job_id: str, user: User) -> Job:
        """The job, if it belongs to this person's company. Anyone else's looks as if it did not exist."""
        try:
            uuid.UUID(job_id)
        except ValueError:
            raise HTTPException(404, "Job not found") from None
        job = store.get(job_id)
        if job is None or job.company_id is None or job.company_id != user.company_id:
            raise HTTPException(404, "Job not found")
        return job

    def _report_or_404(job_id: str, user: User) -> Report:
        _job_or_404(job_id, user)
        report = store.load_report(job_id)
        if report is None:
            raise HTTPException(404, "Report not ready")
        return report

    def _reviewer(user: User, typed: ReviewerInput) -> Reviewer:
        """The account says who it is; only the initials are typed. With sign-in off, the name is only a typed one."""
        if settings.auth_mode == "dev":
            return Reviewer(name=typed.name, initials=typed.initials)
        return Reviewer(name=user.name, initials=typed.initials, user_id=user.user_id)

    def _price(duration_s: float, fact_check: bool = False) -> int:
        return scan_price_pence(settings, duration_s, fact_check)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/api/jobs", status_code=201)
    async def create_job(
        user: Member,
        title: str | None = Form(None, min_length=1, max_length=200),
        episode_id: str | None = Form(None, max_length=40),
        video: UploadFile = File(...),
        releases: UploadFile | None = File(None),
        series: str | None = Form(None, max_length=200),
        transmission_date: str | None = Form(None),
        own_brands: str | None = Form(None, max_length=200),
    ) -> Job:
        """An episode's programme, or with a ``title`` in place of ``episode_id`` a one-off outside any project."""
        project, episode = projects.episode(episode_id, user.company_id) if episode_id else (None, None)
        earlier = store.get(episode.job_id) if episode and episode.job_id else None
        if earlier and earlier.status not in (JobStatus.AWAITING_PAYMENT, JobStatus.FAILED):
            raise HTTPException(409, "This episode already has a scan. Add another episode for a new version.")
        if episode is None and not (title and title.strip()):
            raise HTTPException(422, "Give a title or an episode")
        try:
            tx_date = date.fromisoformat(transmission_date) if transmission_date else None
        except ValueError:
            raise HTTPException(422, "transmission_date must be YYYY-MM-DD") from None
        series = series.strip() if series and series.strip() else None
        video_ext = extension(video, ALLOWED_VIDEO_EXTENSIONS, "video")
        release_ext = extension(releases, ALLOWED_RELEASE_EXTENSIONS, "release file") if releases else None
        job_id = str(uuid.uuid4())
        work = store.job_dir(job_id)
        work.mkdir(parents=True)
        try:
            source = work / f"source{video_ext}"
            await save_upload(video, source, settings.max_upload_bytes)
            if releases and release_ext:
                release_path = work / f"releases{release_ext}"
                await save_upload(releases, release_path, MAX_FORM_BYTES)
                parse_releases(release_path)  # validate early, fail fast
            info = media.probe(source)
            check_duration(info, settings.max_duration_s)
        except IntakeError as exc:
            shutil.rmtree(work, ignore_errors=True)
            raise HTTPException(422, str(exc)) from exc
        except ReleaseParseError as exc:
            shutil.rmtree(work, ignore_errors=True)
            raise HTTPException(422, f"Release file invalid: {exc}") from exc
        except media.MediaError as exc:
            shutil.rmtree(work, ignore_errors=True)
            raise HTTPException(422, f"Video could not be read: {exc}") from exc
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise
        free = (0 < info.duration_s <= settings.free_test_minutes * 60) and accounts.free_test_available(user)
        job = Job(
            job_id=job_id, title=episode.title if episode else (title or "").strip(),
            status=JobStatus.AWAITING_PAYMENT, video_filename=Path(video.filename or "").name,
            duration_s=info.duration_s, quote_pence=0 if free else _price(info.duration_s), free_test=free,
            fact_check=False,  # an extra, chosen at checkout
            quality=assess_quality(info, source.stat().st_size, settings.min_bitrate_mbps,
                                   settings.recommended_bitrate_mbps),
            currency=settings.currency, company_id=user.company_id, episode_id=episode_id,
            series=project.name if project else series,
            transmission_date=episode.transmission_date if episode else tx_date,
            own_brands=project.own_brands if project
            else [b.strip() for b in (own_brands or "").split(",") if b.strip()],
            footage_days=project.footage_days if project else DEFAULT_FOOTAGE_DAYS,
        )
        store.save(job)
        if episode is not None:
            try:
                projects.attach_job(episode.episode_id, episode.job_id, job_id)
            except AccountError:
                store.delete(job_id)
                raise
            if earlier:
                store.delete(earlier.job_id)
        return job

    @app.post("/api/jobs/{job_id}/checkout")
    def checkout(job_id: str, user: Member, background: BackgroundTasks,
                 fact_check: bool = Form(False)) -> dict[str, object]:
        job = _job_or_404(job_id, user)
        if job.status is not JobStatus.AWAITING_PAYMENT:
            raise HTTPException(409, f"Job is already {job.status.value}")
        if fact_check and providers.facts is None:  # never charge for what cannot be done
            raise HTTPException(422, "Fact checking is not available, so it cannot be added.")
        job.fact_check = fact_check
        job.quote_pence = 0 if job.free_test else _price(job.duration_s or 0.0, fact_check)
        choice = {"fact_check": job.fact_check, "quote_pence": job.quote_pence}
        if job.free_test:
            if not store.queue(job_id, **choice):
                raise HTTPException(409, "This scan has already been started")
            try:
                accounts.claim_free_test(user, job_id)
            except AccountError:  # used by another upload since this one was priced
                job.free_test, job.quote_pence = False, _price(job.duration_s or 0.0, fact_check)
                store.save(job)  # back to awaiting payment, at the full price
                raise HTTPException(409, "Your free test has been used since this was priced. The price is now "
                                         f"{price_text(job.quote_pence, job.currency)}.") from None
        result = CheckoutResult(paid=True) if job.free_test else billing.start_checkout(job)
        if not result.paid:
            store.change_unpaid(job_id, **choice)  # so that what is paid for is what gets run
        elif job.free_test or store.queue(job_id, **choice):
            background.add_task(scans.process, job_id)
        return {"job_id": job_id, "paid": result.paid, "checkout_url": result.checkout_url}

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str, user: Member) -> Job:
        return _job_or_404(job_id, user)

    @app.get("/api/jobs/{job_id}/report")
    def get_report(job_id: str, user: Member) -> Report:
        """Everything the scan found, whatever the project's scan settings list."""
        report = _report_or_404(job_id, user)
        return report if show_cost else report.model_copy(update={"cost": None})

    @app.get("/api/jobs/{job_id}/report.pdf")
    def get_report_pdf(job_id: str, user: Member) -> Response:
        """The reviewer's PDF. DRAFT until every category is signed against this analysis."""
        raw = _report_or_404(job_id, user)
        report = reviews.effective(raw)  # as the reviewer sees it, with their merges
        state = reviews.state(raw)
        job = _job_or_404(job_id, user)
        gone = footage_gone(job)
        try:
            pdf = render_pdf(report, state, utcnow(), None if gone else store.job_dir(job_id) / "frames",
                             footage=footage_note(job) if gone else None)
        except PdfUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        label = "final" if state.overview.complete else "draft"
        return Response(
            content=pdf, media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="release-me-{job_id}-{label}.pdf"',
                     "Cache-Control": "no-store"},
        )

    @app.get("/api/jobs/{job_id}/redactions")
    def get_redactions(job_id: str, user: Member) -> RedactionList:
        return build_redaction_list(reviews.effective(_report_or_404(job_id, user)))

    @app.get("/api/jobs/{job_id}/redactions.csv")
    def get_redactions_csv(job_id: str, user: Member) -> Response:
        body = to_csv(get_redactions(job_id, user))
        return Response(
            content=body,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="blur-list-{job_id}.csv"'},
        )

    @app.get("/api/jobs/{job_id}/proxy")
    def get_proxy(job_id: str, user: Member) -> FileResponse:
        """Review copy for the player. FileResponse answers HTTP Range requests (RFC 9110 s14)."""
        job = _job_or_404(job_id, user)
        path = store.job_dir(job_id) / "proxy.mp4"
        if footage_gone(job) or not path.is_file():
            raise HTTPException(404, "No review copy for this job")
        return FileResponse(path, media_type="video/mp4")

    # ---- reviewer decisions and sign-off
    @app.get("/api/jobs/{job_id}/review")
    def get_review(job_id: str, user: Member) -> ReviewState:
        return reviews.state(_report_or_404(job_id, user))

    @app.post("/api/jobs/{job_id}/review/decisions")
    def post_decision(job_id: str, user: Member, body: DecisionRequest) -> ReviewState:
        report = _report_or_404(job_id, user)
        with _review_errors_as_http():
            reviews.decide_together(report, body.finding_ids, body.decision, body.note,
                                    _reviewer(user, body.reviewer))
        return reviews.state(report)

    @app.post("/api/jobs/{job_id}/review/signoffs")
    def post_signoff(job_id: str, user: Member, body: SignOffRequest) -> ReviewState:
        report = _report_or_404(job_id, user)
        with _review_errors_as_http():
            reviews.sign_off(report, body.category, _reviewer(user, body.reviewer), body.confirm)
        return reviews.state(report)

    @app.post("/api/jobs/{job_id}/review/merges")
    def post_merge(job_id: str, user: Member, body: MergeRequest) -> ReviewState:
        report = _report_or_404(job_id, user)
        with _review_errors_as_http():
            reviews.merge(report, body.keep_id, body.absorb_id, body.reason, _reviewer(user, body.reviewer))
        return reviews.state(report)

    @app.post("/api/jobs/{job_id}/review/unmerge")
    def post_unmerge(job_id: str, user: Member, body: UnmergeRequest) -> ReviewState:
        report = _report_or_404(job_id, user)
        with _review_errors_as_http():
            reviews.unmerge(report, body.finding_id, body.reason, _reviewer(user, body.reviewer))
        return reviews.state(report)

    def _people_released(job: Job) -> list[ReleaseRecord]:
        """Who the reviewer can choose from: the production's own list as it is now, not as it was at the scan."""
        found = [r for r in scans.releases_of(job) if r.release_type == "contributor"]
        return sorted(found, key=lambda r: r.full_name.casefold())

    @app.post("/api/jobs/{job_id}/review/names")
    def post_name(job_id: str, user: Member, body: NameRequest) -> ReviewState:
        job, report = _job_or_404(job_id, user), _report_or_404(job_id, user)
        release = next((r for r in _people_released(job) if r.release_id == body.release_id), None)
        if release is None:
            raise HTTPException(404, "That name is no longer on the list. Reload the page.")
        with _review_errors_as_http():
            reviews.name(report, body.finding_ids, release, _reviewer(user, body.reviewer))
        return reviews.state(report)

    @app.post("/api/jobs/{job_id}/review/unname")
    def post_unname(job_id: str, user: Member, body: UnnameRequest) -> ReviewState:
        report = _report_or_404(job_id, user)
        with _review_errors_as_http():
            reviews.unname(report, body.finding_id, _reviewer(user, body.reviewer))
        return reviews.state(report)

    @app.post("/api/jobs/{job_id}/review/reopen")
    def post_reopen(job_id: str, user: Member, body: ReopenRequest) -> ReviewState:
        report = _report_or_404(job_id, user)
        with _review_errors_as_http():
            reviews.reopen(report, body.category, body.reason, _reviewer(user, body.reviewer))
        return reviews.state(report)

    def _frame_or_404(job_id: str, index: int, user: User) -> Path:
        job = _job_or_404(job_id, user)
        path = frame_path(store.job_dir(job_id) / "frames", index)
        if footage_gone(job) or index < 0 or not path.is_file():
            raise HTTPException(404, "Frame not found")
        return path

    @app.get("/api/jobs/{job_id}/frames/{index}")
    def get_frame(job_id: str, index: int, user: Member) -> FileResponse:
        return FileResponse(_frame_or_404(job_id, index, user), media_type="image/jpeg")

    @app.get("/api/jobs/{job_id}/frames/{index}/close-up")
    def get_close_up(job_id: str, index: int, user: Member, x: Share, y: Share, w: Size, h: Size) -> Response:
        """Part of a frame, small enough for a page that shows hundreds of them."""
        picture = crop_frame(_frame_or_404(job_id, index, user), (x, y, w, h))
        return Response(picture, media_type="image/jpeg", headers={"Cache-Control": CLOSE_UP_CACHE})

    @app.get("/api/jobs/{job_id}/releases/{release_id}/photo")
    def get_release_photo(job_id: str, release_id: str, user: Member) -> FileResponse:
        """The photo on a release form, to compare with the person the scan matched to it."""
        job = _job_or_404(job_id, user)
        release = next((r for r in _people_released(job) if r.release_id == release_id), None)
        if release is None or release.reference_image is None:
            raise HTTPException(404, "There is no photo with that release.")
        return FileResponse(release.reference_image, media_type="image/jpeg",
                            headers={"Cache-Control": "private, no-cache"})

    @app.get("/api/series")
    def get_series(user: Member, name: str = Query(..., min_length=1, max_length=200)) -> SeriesReport:
        reports = [r for j in store.list_jobs()
                   if j.company_id == user.company_id and j.series == name and j.status is JobStatus.COMPLETE
                   and (r := store.load_report(j.job_id)) is not None]
        if not reports:
            raise HTTPException(404, "No completed episodes for this series")
        return build_series_report(name, reports)

    @app.get("/series", response_class=HTMLResponse)
    def series_page(user: Member, name: str = Query(..., min_length=1, max_length=200)) -> str:
        return render_series_html(get_series(user, name))

    @app.get("/jobs/{job_id}/report", response_class=HTMLResponse)
    def report_page(job_id: str, user: Member) -> str:
        raw = _report_or_404(job_id, user)
        report = reviews.effective(raw)  # as the reviewer sees it, with their merges
        job = _job_or_404(job_id, user)
        gone = footage_gone(job)
        has_proxy = not gone and (store.job_dir(job_id) / "proxy.mp4").is_file()
        base = f"/api/jobs/{job_id}"
        return render_html(
            report, frame_url_prefix=None if gone else f"{base}/frames/", redaction_url=f"{base}/redactions",
            footage=footage_note(job),
            review=reviews.state(raw), review_url=f"{base}/review",
            proxy_url=f"{base}/proxy" if has_proxy else None, release_url_prefix=f"{base}/releases/",
            pdf_url=f"{base}/report.pdf",
            signed_in_as=None if settings.auth_mode == "dev" else user.name, show_cost=show_cost,
            episode_url=f"/episodes/{job.episode_id}" if job.episode_id else None,
            released=_people_released(job),
        )

    return app


app = create_app()
