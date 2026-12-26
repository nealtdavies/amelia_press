"""Speed and load: scans that run together, turns between companies, and room on disk."""

import shutil
import threading
import time
from collections import namedtuple
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from release_me import limits, media, scans, work_order
from release_me.api import create_app
from release_me.config import Settings
from release_me.db import SqliteDatabase
from release_me.fair_queue import FairQueue
from release_me.logo_search import LogoSearch
from release_me.models import JobStatus
from release_me.storage import JobStore

Usage = namedtuple("Usage", "total used free")
WAIT_S = 30


def _settings(tmp_path: Path, **changes) -> Settings:
    return Settings(**{**Settings.from_env().__dict__, "data_dir": tmp_path, **changes})


def _upload(client: TestClient, video: Path, **data) -> str:
    with video.open("rb") as fh:
        reply = client.post("/api/jobs", data=data or {"title": "Ep"}, files={"video": ("ep.mp4", fh, "video/mp4")})
    assert reply.status_code == 201, reply.text
    return reply.json()["job_id"]


def _finished(store: JobStore, job_ids: list[str]) -> list[JobStatus]:
    deadline = time.monotonic() + WAIT_S
    while any(store.get(j).status in scans.UNFINISHED for j in job_ids) and time.monotonic() < deadline:
        time.sleep(0.05)
    return [store.get(j).status for j in job_ids]


def _queued(tmp_path: Path, job_ids: list[str]) -> JobStore:
    store = JobStore(tmp_path, SqliteDatabase(tmp_path))
    for job_id in job_ids:
        store.set_status(job_id, JobStatus.QUEUED)
    return store


def test_companies_take_turns_and_each_keeps_its_own_order() -> None:
    line = FairQueue()
    for company, job in [("a", "a1"), ("a", "a2"), ("a", "a3"), ("b", "b1"), ("c", "c1"), ("c", "c2")]:
        line.add(company, job)
    assert [line.ahead_of(j) for j in ["a1", "b1", "c1", "a2", "c2", "a3"]] == [0, 1, 2, 3, 4, 5]
    assert line.ahead_of("unknown") is None
    assert [line.take() for _ in range(7)] == ["a1", "b1", "c1", "a2", "c2", "a3", None]


def test_a_company_arriving_behind_a_batch_does_not_wait_for_all_of_it() -> None:
    line = FairQueue()
    for number in range(10):
        line.add("big", f"big{number}")
    assert line.take() == "big0"
    line.add("small", "small0")
    assert line.ahead_of("small0") == 1


def test_scans_run_together_when_allowed_each_with_its_own_analysers(
        tmp_path: Path, sample_video: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = TestClient(create_app(_settings(tmp_path)))
    jobs = [_upload(client, sample_video), _upload(client, sample_video)]
    store = _queued(tmp_path, jobs)
    both_scanning = threading.Barrier(2, timeout=WAIT_S)  # breaks, and fails both scans, unless they overlap
    used, real = [], work_order.run_pipeline

    def watched(**kwargs):
        used.append(kwargs["providers"])
        both_scanning.wait()
        return real(**kwargs)

    monkeypatch.setattr(work_order, "run_pipeline", watched)
    with TestClient(create_app(_settings(tmp_path, scans_at_once=2))):
        assert _finished(store, jobs) == [JobStatus.COMPLETE] * 2
    assert used[0] is not used[1]


def test_the_review_copy_is_made_while_the_scan_runs_and_the_sound_is_not_kept(
        tmp_path: Path, sample_video: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started, real_copy, real_scan = threading.Event(), media.make_proxy, work_order.run_pipeline

    def copy(*args, **kwargs):
        started.set()
        return real_copy(*args, **kwargs)

    def scan(**kwargs):
        assert started.wait(WAIT_S), "the review copy did not start before the analysis finished"
        return real_scan(**kwargs)

    monkeypatch.setattr(media, "make_proxy", copy)
    monkeypatch.setattr(work_order, "run_pipeline", scan)
    client = TestClient(create_app(_settings(tmp_path)))
    job_id = _upload(client, sample_video)
    client.post(f"/api/jobs/{job_id}/checkout")
    assert client.get(f"/api/jobs/{job_id}").json()["status"] == "complete"
    work = tmp_path / "jobs" / job_id
    assert (work / "proxy.mp4").is_file() and (work / "frames").is_dir()
    assert not (work / "audio.wav").exists() and not list(work.glob("source.*"))


@pytest.mark.parametrize(("ahead", "said"), [(0, "Yours is next."), (1, "1 programme is ahead of yours."),
                                            (2, "2 programmes are ahead of yours.")])
def test_a_waiting_episode_says_how_many_are_ahead(
        tmp_path: Path, sample_video: Path, monkeypatch: pytest.MonkeyPatch, ahead: int, said: str) -> None:
    monkeypatch.setattr(scans.ScanRunner, "ahead_of", lambda self, job_id: ahead)
    client = TestClient(create_app(_settings(tmp_path)))
    project = client.post("/projects", data={"name": "Series"}).url.path
    episode = client.post(f"{project}/episodes", data={"title": "One"}).url.path
    job_id = _upload(client, sample_video, episode_id=episode.rsplit("/", 1)[1])
    _queued(tmp_path, [job_id])
    assert said in client.get(episode).text


def test_an_upload_there_is_no_room_for_is_refused_before_it_is_received(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = TestClient(create_app(_settings(tmp_path)))
    video = {"video": ("ep.mp4", b"\0" * (3 * 1024 * 1024), "video/mp4")}
    with monkeypatch.context() as full:
        full.setattr(limits.shutil, "disk_usage", lambda path: Usage(100, 99, 1))
        reply = client.post("/api/jobs", data={"title": "Ep"}, files=video)
        assert reply.status_code == 507 and reply.json()["detail"] == limits.NO_ROOM
    # With room it is received and read: these bytes are not a programme.
    assert client.post("/api/jobs", data={"title": "Ep"}, files=video).status_code == 422
    assert not list((tmp_path / "jobs").glob("*/source.*"))


def test_uploads_still_arriving_cannot_claim_the_same_room(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(limits.shutil, "disk_usage", lambda path: Usage(200, 100, 100))
    assert Path(limits.tempfile.gettempdir()).stat().st_dev == tmp_path.stat().st_dev
    space = limits.UploadSpace(tmp_path, keep_free=10)
    assert space.claim(40)  # held twice while it arrives: 80, and 10 kept free
    assert not space.claim(10)
    space.release(40)
    assert space.claim(40)


def test_the_logo_search_uses_every_core_it_is_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("os.sched_getaffinity", lambda pid: set(range(12)))
    assert LogoSearch().workers == 12
    assert LogoSearch(workers=2).workers == 2


def test_one_scan_at_a_time_unless_the_server_is_set_for_more(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RELEASE_ME_SCANS_AT_ONCE", raising=False)
    assert Settings.from_env().scans_at_once == 1
    monkeypatch.setenv("RELEASE_ME_SCANS_AT_ONCE", "0")
    assert Settings.from_env().scans_at_once == 1
    monkeypatch.setenv("RELEASE_ME_SCANS_AT_ONCE", "3")
    assert Settings.from_env().scans_at_once == 3


def test_the_disk_has_room_for_these_tests() -> None:
    """A failure elsewhere with status 507 means the test machine is full, not that the program is wrong."""
    assert shutil.disk_usage(Path(limits.tempfile.gettempdir())).free > Settings.from_env().min_free_bytes
