"""Each scan on a computer of its own: the folder it is given, what it sends back, and how the website watches it.

Cloud Run itself is stood in for here. Its requests and replies follow Google's published API description
(https://run.googleapis.com/$discovery/rest?version=v2); they have not been tried against the live service.
"""

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from release_me import api, cloud_run, housekeeping, scans, work_order, worker
from release_me.cloud_run import CloudRunError, CloudRunJob, Outcome
from release_me.config import Settings
from release_me.db import SqliteDatabase
from release_me.models import Job, JobStatus, MediaInfo, Report, ReleaseRecord, utcnow
from release_me.storage import JobStore

WAIT_S = 30
NAME = "projects/release-me/locations/europe-west2/jobs/scan"


@pytest.fixture(autouse=True)
def quick_rounds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(housekeeping, "EVERY_S", 0.02)
    monkeypatch.setattr(scans, "RESULT_GRACE", timedelta(seconds=0.05))


def _settings(tmp_path: Path, **changes) -> Settings:
    return Settings(**{**Settings.from_env().__dict__, "data_dir": tmp_path / "site",
                       "shared_jobs_dir": tmp_path / "shared", **changes})


def _wait(condition) -> None:
    deadline = time.monotonic() + WAIT_S
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert condition(), "timed out"


class Cloud:
    """Stands in for Cloud Run. ``behaviour`` is what the computer it "starts" does with the folder."""

    def __init__(self, behaviour) -> None:
        self.behaviour = behaviour
        self.started: list[str] = []
        self.ended: dict[str, Outcome] = {}

    def start(self, scan_id: str) -> str:
        execution = f"{NAME}/executions/{len(self.started) + 1}"
        self.started.append(execution)
        self.ended[execution] = self.behaviour(scan_id)
        return execution

    def outcome(self, execution: str) -> Outcome:
        return self.ended.get(execution, Outcome.RUNNING)


def _site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cloud: Cloud) -> TestClient:
    monkeypatch.setattr(api, "CloudRunJob", lambda name, token: cloud)
    monkeypatch.setattr(api, "server_account_token", lambda: lambda: "token")
    return TestClient(api.create_app(_settings(tmp_path, cloud_run_job=NAME)))


def _the_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The real program the other computer runs, with a data folder of its own that must stay empty."""
    def run(scan_id: str) -> Outcome:
        with monkeypatch.context() as environment:
            environment.setenv("RELEASE_ME_DATA_DIR", str(tmp_path / "computer"))
            environment.setenv("RELEASE_ME_JOBS_DIR", str(tmp_path / "shared"))
            return Outcome.SUCCEEDED if worker.main(scan_id) == 0 else Outcome.FAILED
    return run


def _upload(client: TestClient, video: Path) -> str:
    with video.open("rb") as fh:
        reply = client.post("/api/jobs", data={"title": "Ep"}, files={"video": ("ep.mp4", fh, "video/mp4")})
    assert reply.status_code == 201, reply.text
    return reply.json()["job_id"]


def _store(tmp_path: Path) -> JobStore:
    return JobStore(tmp_path / "site", SqliteDatabase(tmp_path / "site"), tmp_path / "shared")


def _paid(client: TestClient, job_id: str) -> None:
    assert client.post(f"/api/jobs/{job_id}/checkout").status_code == 200


def _findings(report: Report) -> list[dict]:
    return [f.model_dump(exclude={"finding_id"}) for f in report.findings]


def test_a_scan_on_its_own_computer_gives_the_website_everything(
        tmp_path: Path, sample_video: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cloud = Cloud(_the_worker(tmp_path, monkeypatch))
    with _site(tmp_path, monkeypatch, cloud) as client:
        job_id = _upload(client, sample_video)
        _paid(client, job_id)
        store = _store(tmp_path)
        _wait(lambda: store.get(job_id).status not in scans.UNFINISHED)
        assert store.get(job_id).status is JobStatus.COMPLETE and len(cloud.started) == 1
        folder = store.job_dir(job_id)
        assert folder.parent == tmp_path / "shared"
        assert (folder / "report.json").is_file() and (folder / "proxy.mp4").is_file()
        assert list((folder / "frames").glob("frame_*.jpg"))
        assert not list(folder.glob("source.*")) and not (folder / work_order.ORDER_FILE).exists()
        assert not (folder / work_order.PHOTO_DIR).exists() and not (folder / "audio.wav").exists()
        assert client.get(f"/jobs/{job_id}/report").status_code == 200
    assert not (tmp_path / "computer").exists()  # the other computer opened no database


def test_the_report_is_the_same_wherever_the_scan_runs(
        tmp_path: Path, sample_video: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reports = []
    for where in ("here", "there"):
        place = tmp_path / where
        if where == "there":
            site = _site(place, monkeypatch, Cloud(_the_worker(place, monkeypatch)))
        else:
            site = TestClient(api.create_app(_settings(place)))
        with site as client:
            job_id = _upload(client, sample_video)
            _paid(client, job_id)
            store = _store(place)
            _wait(lambda store=store, job_id=job_id: store.get(job_id).status not in scans.UNFINISHED)
            reports.append(store.load_report(job_id))
    here, there = reports
    assert _findings(here) == _findings(there) and here.notices == there.notices
    assert here.frame_times == there.frame_times


def test_the_folder_carries_copies_of_the_release_photos(tmp_path: Path, sample_video: Path) -> None:
    folder = tmp_path / "job"
    folder.mkdir()
    (folder / "source.mp4").write_bytes(sample_video.read_bytes())
    photo = tmp_path / "forms" / "someone.jpg"
    photo.parent.mkdir()
    Image.new("RGB", (8, 8)).save(photo)
    releases = [ReleaseRecord(release_id="R1", full_name="A Person", reference_image=str(photo)),
                ReleaseRecord(release_id="R2", full_name="B Person")]
    job = Job(job_id="j1", title="Ep", status=JobStatus.QUEUED, video_filename="ep.mp4")
    work_order.write(folder, job, releases, _settings(tmp_path))
    first, second = work_order.read(folder).releases
    assert first.reference_image == "release-photos/0000.jpg" and second.reference_image is None
    assert (folder / first.reference_image).read_bytes() == photo.read_bytes()
    work_order.clear(folder)
    assert sorted(p.name for p in folder.iterdir()) == ["source.mp4"] and photo.is_file()


def _paid_job(tmp_path: Path, client: TestClient, video: Path) -> tuple[str, JobStore]:
    job_id = _upload(client, video)
    _paid(client, job_id)
    return job_id, _store(tmp_path)


def test_a_restarted_website_watches_the_computer_already_running(
        tmp_path: Path, sample_video: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cloud = Cloud(lambda scan_id: Outcome.RUNNING)
    with _site(tmp_path, monkeypatch, cloud) as client:
        job_id, store = _paid_job(tmp_path, client, sample_video)
        _wait(lambda: store.get(job_id).execution is not None)
    job = store.get(job_id)  # the website has stopped; the computer has not finished
    assert job.status is JobStatus.PROCESSING and job.execution == cloud.started[0] and job.attempts == 1

    cloud.ended[job.execution] = _the_worker(tmp_path, monkeypatch)(job_id)  # it finishes while the site is away
    with _site(tmp_path, monkeypatch, cloud):
        _wait(lambda: store.get(job_id).status not in scans.UNFINISHED)
    assert store.get(job_id).status is JobStatus.COMPLETE
    assert len(cloud.started) == 1 and store.get(job_id).attempts == 1  # nothing was paid for twice


@pytest.mark.parametrize(("reports_its_error", "starts"), [(False, scans.MAX_ATTEMPTS), (True, 1)])
def test_only_a_computer_that_stops_without_a_word_is_replaced(
        tmp_path: Path, sample_video: Path, monkeypatch: pytest.MonkeyPatch, reports_its_error: bool,
        starts: int) -> None:
    def fails(scan_id: str) -> Outcome:
        if reports_its_error:
            (tmp_path / "shared" / scan_id / work_order.FAILED_FILE).touch()
        return Outcome.FAILED

    cloud = Cloud(fails)
    with _site(tmp_path, monkeypatch, cloud) as client:
        job_id, store = _paid_job(tmp_path, client, sample_video)
        _wait(lambda: store.get(job_id).status not in scans.UNFINISHED)
    assert store.get(job_id).status is JobStatus.FAILED and len(cloud.started) == starts
    assert not store.job_dir(job_id).exists()  # the customer's programme is not kept


def test_a_computer_that_says_it_succeeded_is_never_paid_for_again(
        tmp_path: Path, sample_video: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cloud = Cloud(lambda scan_id: Outcome.SUCCEEDED)  # but it left no report
    with _site(tmp_path, monkeypatch, cloud) as client:
        job_id, store = _paid_job(tmp_path, client, sample_video)
        _wait(lambda: store.get(job_id).status not in scans.UNFINISHED)
    assert store.get(job_id).status is JobStatus.FAILED and len(cloud.started) == 1


def test_not_being_able_to_ask_is_not_taken_as_the_end(
        tmp_path: Path, sample_video: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    finish = _the_worker(tmp_path, monkeypatch)

    class Flaky(Cloud):
        asked = 0

        def outcome(self, execution: str) -> Outcome:
            self.asked += 1
            if self.asked < 4:
                raise CloudRunError("network error")
            return finish(execution_of[execution])

    execution_of: dict[str, str] = {}
    cloud = Flaky(lambda scan_id: Outcome.RUNNING)
    with _site(tmp_path, monkeypatch, cloud) as client:
        job_id, store = _paid_job(tmp_path, client, sample_video)
        execution_of[cloud.started[0]] = job_id
        _wait(lambda: store.get(job_id).status not in scans.UNFINISHED)
    assert cloud.asked >= 4 and store.get(job_id).status is JobStatus.COMPLETE and len(cloud.started) == 1


# ---------------------------------------------------------------- a website that sleeps between visits

def _runner(tmp_path: Path, cloud: Cloud, **changes) -> tuple[scans.ScanRunner, JobStore]:
    """The scan runner alone, so that each look at the computers is one the test asks for."""
    store = _store(tmp_path)
    settings = _settings(tmp_path, cloud_run_job=NAME, **changes)
    return scans.ScanRunner(settings, store, None, None, None, cloud), store


def _report(job_id: str) -> Report:
    media = MediaInfo(duration_s=1.0, has_audio=False)
    return Report(job_id=job_id, title="Ep", media=media, provider_set="test", findings=[])


def _with_programme(store: JobStore, job_id: str) -> None:
    store.job_dir(job_id).mkdir(parents=True, exist_ok=True)
    (store.job_dir(job_id) / "source.mp4").touch()


def _waiting(store: JobStore, company: str, job_id: str, paid_at: int) -> None:
    store.save(Job(job_id=job_id, title="Ep", status=JobStatus.QUEUED, video_filename="ep.mp4", company_id=company,
                   queued_at=datetime(2026, 1, 1, 0, paid_at, tzinfo=UTC)))
    _with_programme(store, job_id)


def _statuses(store: JobStore, *job_ids: str) -> list[str]:
    return [store.get(job_id).status.value for job_id in job_ids]


def test_no_more_computers_than_allowed_are_started_and_companies_take_turns(tmp_path: Path) -> None:
    cloud = Cloud(lambda scan_id: Outcome.RUNNING)
    runner, store = _runner(tmp_path, cloud, scans_at_once=2)
    for paid_at, job_id in enumerate(["big1", "big2", "big3"]):
        _waiting(store, "big", job_id, paid_at)
    _waiting(store, "small", "small1", 9)
    runner.tick()
    assert _statuses(store, "big1", "big2", "big3", "small1") == ["processing", "queued", "queued", "processing"]
    assert runner.ahead_of("big2") == 0 and runner.ahead_of("big3") == 1 and runner.ahead_of("big1") is None
    runner.tick()
    assert len(cloud.started) == 2  # nothing new while both are busy

    store.save_report(_report("small1"))  # one finishes
    runner.tick()
    assert _statuses(store, "small1", "big2", "big3") == ["complete", "processing", "queued"]
    assert store.get("small1").footage_until is not None and len(cloud.started) == 3


def test_a_start_that_was_never_noted_is_tried_again_but_not_at_once(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cloud = Cloud(lambda scan_id: Outcome.RUNNING)
    runner, store = _runner(tmp_path, cloud)
    store.save(Job(job_id="lost", title="Ep", status=JobStatus.PROCESSING, video_filename="ep.mp4", attempts=1,
                   started_at=utcnow()))  # the server stopped between claiming it and noting its computer
    _with_programme(store, "lost")
    runner.tick()
    assert store.get("lost").status is JobStatus.PROCESSING and not cloud.started
    monkeypatch.setattr(scans, "START_GRACE", timedelta(0))
    runner.tick()
    job = store.get("lost")
    assert job.status is JobStatus.PROCESSING and job.attempts == 2 and job.execution == cloud.started[0]


def test_a_computer_that_has_just_stopped_is_given_time_to_show_its_report(tmp_path: Path) -> None:
    cloud = Cloud(lambda scan_id: Outcome.SUCCEEDED)
    runner, store = _runner(tmp_path, cloud)
    _waiting(store, "a", "j1", 0)
    runner.tick()  # started
    runner.tick()  # seen to have stopped; a shared folder may not show its report yet
    assert store.get("j1").status is JobStatus.PROCESSING and store.get("j1").ended_at is not None
    store.save_report(_report("j1"))
    runner.tick()
    assert store.get("j1").status is JobStatus.COMPLETE


def test_paying_for_a_scan_starts_it_before_the_reply_is_sent(
        tmp_path: Path, sample_video: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cloud = Cloud(lambda scan_id: Outcome.RUNNING)
    monkeypatch.setattr(housekeeping, "run", lambda *parts, **options: None)  # no rounds: only the request may start it
    with _site(tmp_path, monkeypatch, cloud) as client:
        job_id = _upload(client, sample_video)
        reply = client.post(f"/api/jobs/{job_id}/checkout")
        assert reply.status_code == 200 and len(cloud.started) == 1
        assert _store(tmp_path).get(job_id).execution == cloud.started[0]


def test_a_job_folder_that_is_not_there_is_a_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "shared").mkdir()
    assert _the_worker(tmp_path, monkeypatch)("gone") is Outcome.FAILED
    assert not (tmp_path / "shared" / "gone").exists()


def test_the_other_computer_says_when_it_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "shared" / "j1"
    folder.mkdir(parents=True)  # no order in it
    assert _the_worker(tmp_path, monkeypatch)("j1") is Outcome.FAILED
    assert (folder / work_order.FAILED_FILE).is_file()


@pytest.mark.parametrize("scan_id", ["", "..", "../elsewhere", "a/b"])
def test_the_other_computer_only_opens_a_job_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                    scan_id: str) -> None:
    monkeypatch.setenv("RELEASE_ME_JOBS_DIR", str(tmp_path))
    monkeypatch.delenv(cloud_run.SCAN_ID_ENV, raising=False)
    with pytest.raises(ValueError, match="Invalid job id"):
        worker.main(scan_id)


# ---------------------------------------------------------------- what is sent to Google

def _asked(replies: list[tuple[int, dict]]) -> tuple[CloudRunJob, list, list]:
    calls, waits = [], []

    def send(method: str, url: str, headers: dict, body: bytes | None) -> tuple[int, bytes]:
        calls.append((method, url, headers, json.loads(body) if body else None))
        status, reply = replies.pop(0)
        return status, json.dumps(reply).encode()

    return CloudRunJob(NAME, lambda: "token", send=send, sleep=waits.append), calls, waits


def test_a_start_names_the_job_and_the_scan() -> None:
    job, calls, _ = _asked([(200, {"metadata": {"name": f"{NAME}/executions/scan-abc"}})])
    assert job.start("j1") == f"{NAME}/executions/scan-abc"
    method, url, headers, body = calls[0]
    assert method == "POST" and url == f"https://run.googleapis.com/v2/{NAME}:run"
    assert headers["Authorization"] == "Bearer token"
    assert body == {"overrides": {"containerOverrides": [
        {"env": [{"name": "RELEASE_ME_SCAN_ID", "value": "j1"}]}]}}


def test_the_reply_may_write_the_project_as_its_number_but_must_be_our_job() -> None:
    name = "projects/123456" + NAME[NAME.index("/locations/"):] + "/executions/e"
    job, _, _ = _asked([(200, {"metadata": {"name": name}})])
    assert job.start("j1") == name
    other, _, _ = _asked([(200, {"metadata": {"name": "projects/p/locations/europe-west2/jobs/other/executions/e"}})])
    with pytest.raises(CloudRunError, match="did not say which execution"):
        other.start("j1")


def test_a_start_is_repeated_only_when_google_turned_it_away() -> None:
    started = (200, {"metadata": {"name": f"{NAME}/executions/e"}})
    job, calls, waits = _asked([(429, {}), (503, {}), started])
    job.start("j1")
    assert len(calls) == 3 and waits == [2.0, 4.0]
    job, calls, _ = _asked([(500, {"error": {"message": "backend"}})])
    with pytest.raises(CloudRunError, match="500: backend"):
        job.start("j1")
    assert len(calls) == 1  # it may have started, so it is not asked again
    job, calls, _ = _asked([(429, {})] * cloud_run.START_ATTEMPTS)
    with pytest.raises(CloudRunError, match="429"):
        job.start("j1")
    assert len(calls) == cloud_run.START_ATTEMPTS
    job, _, _ = _asked([(200, {})])
    with pytest.raises(CloudRunError, match="which execution"):
        job.start("j1")


@pytest.mark.parametrize(("status", "reply", "outcome"), [
    (200, {}, Outcome.RUNNING),
    (200, {"runningCount": 1}, Outcome.RUNNING),
    (200, {"completionTime": "2026-12-26T10:00:00Z", "succeededCount": 1}, Outcome.SUCCEEDED),
    (200, {"completionTime": "2026-12-26T10:00:00Z", "failedCount": 1}, Outcome.FAILED),
    (404, {}, Outcome.FAILED),
])
def test_how_an_execution_ended_is_read_from_google_s_reply(status: int, reply: dict, outcome: Outcome) -> None:
    job, calls, _ = _asked([(status, reply)])
    assert job.outcome(f"{NAME}/executions/e") is outcome
    assert calls[0][:2] == ("GET", f"https://run.googleapis.com/v2/{NAME}/executions/e")


def test_a_refusal_to_answer_is_an_error_and_the_job_name_is_checked() -> None:
    job, _, _ = _asked([(403, {"error": {"message": "not allowed"}})])
    with pytest.raises(CloudRunError, match="403: not allowed"):
        job.outcome(f"{NAME}/executions/e")
    with pytest.raises(CloudRunError, match="RELEASE_ME_CLOUD_RUN_JOB"):
        CloudRunJob("scan", lambda: "token")
