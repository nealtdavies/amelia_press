"""HTTP API and minimal web front end.

Run locally:  uvicorn release_me.api:app --reload
"""

from __future__ import annotations

import logging
import shutil
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response

from . import media
from .billing import get_billing_gateway, quote_pence
from .config import ALLOWED_RELEASE_EXTENSIONS, ALLOWED_VIDEO_EXTENSIONS, Settings
from .intake import IntakeError, assess_quality, check_duration
from .models import Job, JobStatus, QualityStatus, Report, utcnow
from .pdf import PdfUnavailable, render_pdf
from .pipeline import run_pipeline
from .providers import get_provider_set
from .redaction import RedactionList, build_redaction_list, to_csv
from .releases import ReleaseParseError, parse_releases
from .review import (
    DecisionRequest,
    MergeRequest,
    ReopenRequest,
    ReviewError,
    ReviewState,
    ReviewStore,
    SignOffRequest,
    UnmergeRequest,
)
from .report import render_html, render_series_html
from .series import SeriesReport, build_series_report
from .storage import JobStore

log = logging.getLogger(__name__)
CHUNK_BYTES = 1024 * 1024


@contextmanager
def _review_errors_as_http() -> Iterator[None]:
    """Turn a refused review action into the HTTP status it carries."""
    try:
        yield
    except ReviewError as exc:
        raise HTTPException(exc.status, str(exc)) from exc

UPLOAD_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Release Me</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
 body{font:15px/1.5 system-ui,sans-serif;max-width:640px;margin:48px auto;padding:0 16px;color:#1b1f24}
 label{display:block;margin:16px 0 4px;font-weight:600}
 input{font:inherit}
 button{margin-top:20px;padding:8px 18px;font:inherit;background:#3b4cca;color:#fff;border:0;border-radius:6px}
 .hint{color:#5b6573;font-size:13px}
</style></head><body>
<h1>Release Me</h1>
<p>Upload a programme and its release documents to generate a clearance report.</p>
<form id="f">
 <label for="title">Programme title</label><input id="title" name="title" required>
 <label for="series">Series (optional, enables series-wide brand totals)</label><input id="series" name="series">
 <label for="own_brands">Channel and production company (optional, separated by commas; their own logos
 will not be flagged)</label><input id="own_brands" name="own_brands" maxlength="200">
 <label for="transmission_date">Transmission date (optional)</label>
 <input id="transmission_date" name="transmission_date" type="date">
 <label for="video">Video file</label><input id="video" name="video" type="file" required>
 <div class="hint">Programmes up to 3 hours. Best results from a master of at least 8 Mbps
 (10 Mbps recommended); lower quality is accepted with a warning.</div>
 <label for="releases">Release documents (CSV or JSON, optional)</label>
 <input id="releases" name="releases" type="file" accept=".csv,.json">
 <div class="hint">Columns: release_id, full_name, age, profession, location, release_type, signed,
 is_minor, consent_by, identification_allowed (full / first_name / none)</div>
 <button type="submit">Upload &amp; get quote</button>
</form>
<p id="out" role="status"></p>
<script>
const out = document.getElementById("out");
document.getElementById("f").addEventListener("submit", async (e) => {
  e.preventDefault();
  out.textContent = "Uploading…";
  const fd = new FormData(e.target);
  if (!fd.get("releases") || !fd.get("releases").size) fd.delete("releases");
  for (const k of ["series", "transmission_date"]) if (!fd.get(k)) fd.delete(k);
  let r = await fetch("/api/jobs", {method: "POST", body: fd});
  let job = await r.json();
  if (!r.ok) { out.textContent = "Error: " + job.detail; return; }
  const price = (job.quote_pence / 100).toFixed(2) + " " + job.currency.toUpperCase();
  const mark = {ok: "\\u2713 ", low: "\\u26A0 ", unknown: "? "}[job.quality.status];
  if (!confirm("Quote: " + price + ".\\n\\n" + mark + job.quality.message + "\\n\\nProceed to payment?")) {
    out.textContent = "Cancelled."; return;
  }
  r = await fetch(`/api/jobs/${job.job_id}/checkout`, {method: "POST"});
  job = await r.json();
  if (!r.ok) { out.textContent = "Error: " + job.detail; return; }
  if (job.checkout_url) { location.href = job.checkout_url; return; }
  const poll = async () => {
    const s = await (await fetch(`/api/jobs/${job.job_id}`)).json();
    out.textContent = "Status: " + s.status + (s.error ? " — " + s.error : "");
    if (s.status === "complete") location.href = `/jobs/${s.job_id}/report`;
    else if (s.status !== "failed") setTimeout(poll, 2000);
  };
  poll();
});
</script></body></html>"""


async def _save_upload(upload: UploadFile, dest: Path, limit: int) -> None:
    written = 0
    with dest.open("wb") as fh:
        while chunk := await upload.read(CHUNK_BYTES):
            written += len(chunk)
            if written > limit:
                raise HTTPException(413, "File exceeds the maximum upload size")
            fh.write(chunk)
    if written == 0:
        raise HTTPException(400, f"Uploaded file '{upload.filename}' is empty")


def _extension(upload: UploadFile, allowed: frozenset[str], what: str) -> str:
    ext = Path(upload.filename or "").suffix.lower()
    if ext not in allowed:
        raise HTTPException(415, f"Unsupported {what} type '{ext}'. Allowed: {', '.join(sorted(allowed))}")
    return ext


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    store = JobStore(settings.data_dir)
    reviews = ReviewStore(store)
    billing = get_billing_gateway(settings)
    providers = get_provider_set(settings.provider_set, settings.face_model_dir, settings.music_vendor)
    app = FastAPI(title="Release Me", version="0.4.0")

    def _job_or_404(job_id: str) -> Job:
        try:
            uuid.UUID(job_id)
        except ValueError:
            raise HTTPException(404, "Job not found") from None
        job = store.get(job_id)
        if job is None:
            raise HTTPException(404, "Job not found")
        return job

    def _process(job_id: str) -> None:
        job = store.set_status(job_id, JobStatus.PROCESSING)
        work = store.job_dir(job_id)
        try:
            release_files = sorted(work.glob("releases.*"))
            releases = parse_releases(release_files[0]) if release_files else []
            video = next(work.glob("source.*"))
            report = run_pipeline(
                job_id=job_id, title=job.title, video=video, work_dir=work,
                releases=releases, providers=providers,
                scene_threshold=settings.scene_threshold,
                allow_public_figures=settings.allow_public_figure_recognition,
                budget_usd=settings.budget_usd_per_45_min,
                series=job.series, transmission_date=job.transmission_date, own_brands=job.own_brands,
            )
            if job.quality is not None and job.quality.status is QualityStatus.LOW:
                report.notices.append(f"Upload quality: {job.quality.message}")
            store.save_report(report)
            if settings.keep_proxy:
                try:
                    media.make_proxy(video, work / "proxy.mp4", settings.proxy_height)
                except media.MediaError:  # the review falls back to stills; the job still succeeds
                    log.exception("job %s: review copy could not be made", job_id)
            if settings.delete_source_after_processing:
                video.unlink(missing_ok=True)  # masters are large; frames suffice for the report
            store.set_status(job_id, JobStatus.COMPLETE)
        except Exception as exc:  # noqa: BLE001 - job boundary: record and surface failure
            log.exception("job %s failed", job_id)
            store.set_status(job_id, JobStatus.FAILED, error=str(exc))

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return UPLOAD_PAGE

    @app.post("/api/jobs", status_code=201)
    async def create_job(
        title: str = Form(..., min_length=1, max_length=200),
        video: UploadFile = File(...),
        releases: UploadFile | None = File(None),
        series: str | None = Form(None, max_length=200),
        transmission_date: str | None = Form(None),
        own_brands: str | None = Form(None, max_length=200),
    ) -> Job:
        try:
            tx_date = date.fromisoformat(transmission_date) if transmission_date else None
        except ValueError:
            raise HTTPException(422, "transmission_date must be YYYY-MM-DD") from None
        series = series.strip() if series and series.strip() else None
        video_ext = _extension(video, ALLOWED_VIDEO_EXTENSIONS, "video")
        release_ext = _extension(releases, ALLOWED_RELEASE_EXTENSIONS, "release file") if releases else None
        job_id = str(uuid.uuid4())
        work = store.job_dir(job_id)
        work.mkdir(parents=True)
        try:
            source = work / f"source{video_ext}"
            await _save_upload(video, source, settings.max_upload_bytes)
            if releases and release_ext:
                release_path = work / f"releases{release_ext}"
                await _save_upload(releases, release_path, 10 * 1024 * 1024)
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
        job = Job(
            job_id=job_id, title=title.strip(), status=JobStatus.AWAITING_PAYMENT,
            video_filename=Path(video.filename or "").name, duration_s=info.duration_s,
            quote_pence=quote_pence(info.duration_s, settings.block_minutes, settings.price_per_block_pence),
            quality=assess_quality(info, source.stat().st_size, settings.min_bitrate_mbps,
                                   settings.recommended_bitrate_mbps),
            currency=settings.currency, series=series, transmission_date=tx_date,
            own_brands=[b.strip() for b in (own_brands or "").split(",") if b.strip()],
        )
        return store.save(job)

    @app.post("/api/jobs/{job_id}/checkout")
    def checkout(job_id: str, background: BackgroundTasks) -> dict[str, object]:
        job = _job_or_404(job_id)
        if job.status is not JobStatus.AWAITING_PAYMENT:
            raise HTTPException(409, f"Job is already {job.status.value}")
        result = billing.start_checkout(job)
        if result.paid:
            store.set_status(job_id, JobStatus.QUEUED)
            background.add_task(_process, job_id)
        return {"job_id": job_id, "paid": result.paid, "checkout_url": result.checkout_url}

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str) -> Job:
        return _job_or_404(job_id)

    @app.get("/api/jobs/{job_id}/report")
    def get_report(job_id: str) -> Report:
        _job_or_404(job_id)
        report = store.load_report(job_id)
        if report is None:
            raise HTTPException(404, "Report not ready")
        return report

    @app.get("/api/jobs/{job_id}/report.pdf")
    def get_report_pdf(job_id: str) -> Response:
        """The reviewer's PDF. DRAFT until every category is signed against this analysis."""
        raw = get_report(job_id)
        report = reviews.effective(raw)  # as the reviewer sees it, with their merges
        state = reviews.state(raw)
        try:
            pdf = render_pdf(report, state, utcnow(), store.job_dir(job_id) / "frames")
        except PdfUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        label = "final" if state.overview.complete else "draft"
        return Response(
            content=pdf, media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="release-me-{job_id}-{label}.pdf"',
                     "Cache-Control": "no-store"},
        )

    @app.get("/api/jobs/{job_id}/redactions")
    def get_redactions(job_id: str) -> RedactionList:
        return build_redaction_list(reviews.effective(get_report(job_id)))

    @app.get("/api/jobs/{job_id}/redactions.csv")
    def get_redactions_csv(job_id: str) -> Response:
        body = to_csv(get_redactions(job_id))
        return Response(
            content=body,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="blur-list-{job_id}.csv"'},
        )

    @app.get("/api/jobs/{job_id}/proxy")
    def get_proxy(job_id: str) -> FileResponse:
        """Review copy for the player. FileResponse answers HTTP Range requests (RFC 9110 s14)."""
        _job_or_404(job_id)
        path = store.job_dir(job_id) / "proxy.mp4"
        if not path.is_file():
            raise HTTPException(404, "No review copy for this job")
        return FileResponse(path, media_type="video/mp4")

    # ---- reviewer decisions and sign-off
    @app.get("/api/jobs/{job_id}/review")
    def get_review(job_id: str) -> ReviewState:
        return reviews.state(get_report(job_id))

    @app.post("/api/jobs/{job_id}/review/decisions")
    def post_decision(job_id: str, body: DecisionRequest) -> ReviewState:
        report = get_report(job_id)
        with _review_errors_as_http():
            reviews.decide(report, body.finding_id, body.decision, body.note, body.reviewer)
        return reviews.state(report)

    @app.post("/api/jobs/{job_id}/review/signoffs")
    def post_signoff(job_id: str, body: SignOffRequest) -> ReviewState:
        report = get_report(job_id)
        with _review_errors_as_http():
            reviews.sign_off(report, body.category, body.reviewer, body.confirm)
        return reviews.state(report)

    @app.post("/api/jobs/{job_id}/review/merges")
    def post_merge(job_id: str, body: MergeRequest) -> ReviewState:
        report = get_report(job_id)
        with _review_errors_as_http():
            reviews.merge(report, body.keep_id, body.absorb_id, body.reason, body.reviewer)
        return reviews.state(report)

    @app.post("/api/jobs/{job_id}/review/unmerge")
    def post_unmerge(job_id: str, body: UnmergeRequest) -> ReviewState:
        report = get_report(job_id)
        with _review_errors_as_http():
            reviews.unmerge(report, body.finding_id, body.reason, body.reviewer)
        return reviews.state(report)

    @app.post("/api/jobs/{job_id}/review/reopen")
    def post_reopen(job_id: str, body: ReopenRequest) -> ReviewState:
        report = get_report(job_id)
        with _review_errors_as_http():
            reviews.reopen(report, body.category, body.reason, body.reviewer)
        return reviews.state(report)

    @app.get("/api/jobs/{job_id}/frames/{index}")
    def get_frame(job_id: str, index: int) -> FileResponse:
        _job_or_404(job_id)
        path = store.job_dir(job_id) / "frames" / f"frame_{index + 1:06d}.jpg"
        if index < 0 or not path.is_file():
            raise HTTPException(404, "Frame not found")
        return FileResponse(path, media_type="image/jpeg")

    @app.get("/api/series")
    def get_series(name: str = Query(..., min_length=1, max_length=200)) -> SeriesReport:
        reports = [r for j in store.list_jobs()
                   if j.series == name and j.status is JobStatus.COMPLETE
                   and (r := store.load_report(j.job_id)) is not None]
        if not reports:
            raise HTTPException(404, "No completed episodes for this series")
        return build_series_report(name, reports)

    @app.get("/series", response_class=HTMLResponse)
    def series_page(name: str = Query(..., min_length=1, max_length=200)) -> str:
        return render_series_html(get_series(name))

    @app.get("/jobs/{job_id}/report", response_class=HTMLResponse)
    def report_page(job_id: str) -> str:
        raw = get_report(job_id)
        report = reviews.effective(raw)  # as the reviewer sees it, with their merges
        has_proxy = (store.job_dir(job_id) / "proxy.mp4").is_file()
        base = f"/api/jobs/{job_id}"
        return render_html(
            report, frame_url_prefix=f"{base}/frames/", redaction_url=f"{base}/redactions",
            review=reviews.state(raw), review_url=f"{base}/review",
            proxy_url=f"{base}/proxy" if has_proxy else None,
            pdf_url=f"{base}/report.pdf",
        )

    return app


app = create_app()
