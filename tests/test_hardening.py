"""What happens when things go wrong: a stopped server, a scan that fails, an upload that is too big."""

import asyncio
import tempfile
import time
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from release_me import scans, work_order
from release_me.api import create_app
from release_me.config import Settings
from release_me.db import SqliteDatabase
from release_me.limits import FORMS_BYTES, OTHER_BYTES, SIGNED_OUT_BYTES, BodyLimit
from release_me.models import Job, JobStatus
from release_me.storage import JobStore

JOB_ID = "00000000-0000-4000-8000-000000000001"


def _settings(tmp_path: Path, **changes) -> Settings:
    return Settings(**{**Settings.from_env().__dict__, "data_dir": tmp_path, **changes})


def _uploaded(tmp_path: Path, video: Path) -> str:
    """A job uploaded and paid for by nobody yet, as the site leaves it."""
    with video.open("rb") as fh:
        client = TestClient(create_app(_settings(tmp_path)))
        return client.post("/api/jobs", data={"title": "Ep"},
                           files={"video": ("ep.mp4", fh, "video/mp4")}).json()["job_id"]


def _left_as(tmp_path: Path, job_id: str, status: JobStatus, attempts: int) -> JobStore:
    store = JobStore(tmp_path, SqliteDatabase(tmp_path))
    job = store.get(job_id)
    job.status, job.attempts = status, attempts
    store.save(job)
    return store


def _restarted(tmp_path: Path, store: JobStore, job_id: str) -> Job:
    """Start the server again and wait for it to deal with what it finds."""
    with TestClient(create_app(_settings(tmp_path))):
        deadline = time.monotonic() + 30
        while store.get(job_id).status in scans.UNFINISHED and time.monotonic() < deadline:
            time.sleep(0.05)
    return store.get(job_id)


@pytest.mark.parametrize("status", [JobStatus.QUEUED, JobStatus.PROCESSING])
def test_a_scan_left_behind_by_a_stopped_server_is_run_again(tmp_path: Path, sample_video: Path, status) -> None:
    job_id = _uploaded(tmp_path, sample_video)
    store = _left_as(tmp_path, job_id, status, attempts=1 if status is JobStatus.PROCESSING else 0)
    job = _restarted(tmp_path, store, job_id)
    assert job.status is JobStatus.COMPLETE and store.load_report(job_id) is not None


def test_a_scan_that_has_stopped_the_server_twice_is_not_paid_for_a_third_time(
        tmp_path: Path, sample_video: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job_id = _uploaded(tmp_path, sample_video)
    store = _left_as(tmp_path, job_id, JobStatus.PROCESSING, attempts=scans.MAX_ATTEMPTS)
    monkeypatch.setattr(work_order, "run_pipeline", lambda **kwargs: pytest.fail("it was run again"))
    job = _restarted(tmp_path, store, job_id)
    assert job.status is JobStatus.FAILED and job.error == scans.FAILED_MESSAGE
    assert not store.job_dir(job_id).exists()  # the customer's programme is not kept


def test_a_scan_whose_programme_has_gone_is_finished_only_if_its_report_was_saved(tmp_path: Path,
                                                                               sample_video: Path) -> None:
    job_id = _uploaded(tmp_path, sample_video)
    store = _left_as(tmp_path, job_id, JobStatus.PROCESSING, attempts=1)
    next(store.job_dir(job_id).glob("source.*")).unlink()
    assert _restarted(tmp_path, store, job_id).status is JobStatus.FAILED


def test_only_the_first_server_process_picks_up_what_was_left(tmp_path: Path, sample_video: Path) -> None:
    job_id = _uploaded(tmp_path, sample_video)
    store = _left_as(tmp_path, job_id, JobStatus.QUEUED, attempts=0)
    other = scans.ScanRunner(_settings(tmp_path), store, None, None, None)
    assert other._take_folder()
    try:
        with TestClient(create_app(_settings(tmp_path))):
            assert store.get(job_id).status is JobStatus.QUEUED
    finally:
        other.close()


def test_a_failed_scan_tells_the_customer_nothing_technical_and_keeps_nothing(
        tmp_path: Path, sample_video: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(**kwargs):
        raise RuntimeError("secret path /srv/data and a vendor's error text")

    monkeypatch.setattr(work_order, "run_pipeline", broken)
    client = TestClient(create_app(_settings(tmp_path)))
    with sample_video.open("rb") as fh:
        job_id = client.post("/api/jobs", data={"title": "Ep"},
                             files={"video": ("ep.mp4", fh, "video/mp4")}).json()["job_id"]
    client.post(f"/api/jobs/{job_id}/checkout")
    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["status"] == "failed" and job["error"] == scans.FAILED_MESSAGE and job["attempts"] == 1
    assert not (tmp_path / "jobs" / job_id).exists()


def test_a_failed_free_test_is_given_back(tmp_path: Path) -> None:
    returned = []

    class Accounts:
        def return_free_test(self, job_id: str) -> None:
            returned.append(job_id)

    store = JobStore(tmp_path)
    job = store.save(Job(job_id=JOB_ID, title="Ep", status=JobStatus.PROCESSING, video_filename="ep.mp4",
                         quote_pence=0, free_test=True))
    scans.ScanRunner(_settings(tmp_path), store, Accounts(), None, None)._fail(job)
    assert returned == [JOB_ID]


def test_half_a_report_is_never_left_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = JobStore(tmp_path)
    store.job_dir(JOB_ID).mkdir(parents=True)
    store.report_path(JOB_ID).write_text("the old report", "utf-8")

    class Report:
        job_id = JOB_ID

        def model_dump_json(self, **kwargs) -> str:
            return "the new report"

    monkeypatch.setattr(Path, "replace", lambda self, target: (_ for _ in ()).throw(OSError("disk gone")))
    with pytest.raises(OSError):
        store.save_report(Report())
    assert store.report_path(JOB_ID).read_text("utf-8") == "the old report"


# ---- upload limits, on the middleware itself
def _send(path: str, *, signed_in: bool, length: int | None, chunks: list[bytes]):
    """One POST through the limit. Returns the status sent back, or None when the app received the body."""
    sent, got = [], []

    async def app(scope, receive, send):
        more = True
        while more:
            message = await receive()
            got.append(message["body"])
            more = message.get("more_body", False)

    async def receive():
        body = chunks.pop(0)
        return {"type": "http.request", "body": body, "more_body": bool(chunks)}

    async def send(message):
        sent.append(message)

    headers = [] if length is None else [(b"content-length", str(length).encode())]
    scope = {"type": "http", "method": "POST", "path": path, "headers": headers,
             "session": {"user_id": "u1"} if signed_in else {}}
    limit = BodyLimit(app, upload_bytes=10 * OTHER_BYTES, upload_dir=Path(tempfile.gettempdir()), keep_free=0)
    asyncio.run(limit(scope, receive, send))
    return sent[0]["status"] if sent else None


@pytest.mark.parametrize(("path", "signed_in", "length", "status"), [
    ("/api/jobs", False, SIGNED_OUT_BYTES + 1, 401),  # refused before a byte is received
    ("/api/jobs", True, 5 * OTHER_BYTES, None),
    ("/api/jobs", True, 100 * FORMS_BYTES, 413),
    ("/episodes/abc/forms", True, FORMS_BYTES, None),
    ("/projects/abc/forms", True, FORMS_BYTES + 1, 413),
    ("/api/jobs/abc/review/decisions", True, OTHER_BYTES + 1, 413),
])
def test_a_body_that_says_it_is_too_big_is_refused_unread(path, signed_in, length, status) -> None:
    chunks = [b"x"]
    assert _send(path, signed_in=signed_in, length=length, chunks=chunks) == status
    assert bool(chunks) == (status is not None)


def test_a_body_that_does_not_say_its_length_is_cut_off_at_the_limit() -> None:
    chunks = [b"x" * SIGNED_OUT_BYTES, b"x", b"never reached"]
    with pytest.raises(HTTPException) as refused:
        _send("/api/jobs", signed_in=False, length=None, chunks=chunks)
    assert refused.value.status_code == 401 and chunks == [b"never reached"]


def test_a_stranger_cannot_fill_the_disk(tmp_path: Path) -> None:
    client = TestClient(create_app(_settings(tmp_path, auth_mode="oidc")))
    reply = client.post("/api/jobs", data={"title": "x"},
                        files={"video": ("x.mp4", b"0" * (SIGNED_OUT_BYTES + 1), "video/mp4")})
    assert reply.status_code == 401 and reply.json() == {"detail": "Sign in first"}
    assert reply.headers["x-content-type-options"] == "nosniff"  # the usual protections still apply
