"""What a website on Cloud Run needs: housekeeping only Google's scheduler can ask for, big files sent in parts, and
a refusal to start where it would lose what it is given."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from release_me import api, housekeeping, serving
from release_me.config import Settings

ACCOUNT = "scheduler@example.iam.gserviceaccount.com"
ADDRESS = "https://releaseme.example"
SIGNED = {"Authorization": "Bearer signed-by-google"}


def _settings(tmp_path: Path, **changes) -> Settings:
    return Settings(**{**Settings.from_env().__dict__, "data_dir": tmp_path, **changes})


def _scheduled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, claims: dict | None) -> tuple[TestClient, list]:
    """A site with a scheduler. ``claims`` is what Google's check of a token gives, or ``None`` when it refuses it."""
    rounds: list[str] = []

    def verify(token: str, audience: str) -> dict:
        assert (token, audience) == ("signed-by-google", ADDRESS)
        if claims is None:
            raise ValueError("Token used too late")
        return claims

    real = housekeeping.router
    monkeypatch.setattr(housekeeping, "router", lambda account, audience, work: real(account, audience, work, verify))
    monkeypatch.setattr(housekeeping, "run", lambda *parts, **options: rounds.append("round"))
    site = api.create_app(_settings(tmp_path, scheduler_account=ACCOUNT, base_url=ADDRESS, auth_mode="oidc",
                                    session_secret="s" * 40, legal_name="Release Me Ltd",
                                    legal_address="1 Example Street", legal_email="legal@releaseme.example"))
    return TestClient(site, base_url=ADDRESS), rounds


def test_the_scheduler_s_call_does_one_round_and_nothing_runs_in_between(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, rounds = _scheduled(tmp_path, monkeypatch, {"email": ACCOUNT, "email_verified": True})
    with client:
        assert rounds == []  # a sleeping site does no rounds of its own
        assert client.post(housekeeping.PATH, headers=SIGNED).status_code == 204
        assert rounds == ["round"]


@pytest.mark.parametrize(("claims", "headers", "status"), [
    ({"email": ACCOUNT, "email_verified": True}, {}, 401),
    ({"email": ACCOUNT, "email_verified": True}, {"Authorization": "Basic abc"}, 401),
    (None, SIGNED, 401),
    ({"email": "someone@else.example", "email_verified": True}, SIGNED, 403),
    ({"email": ACCOUNT, "email_verified": False}, SIGNED, 403),
    ({"email": ACCOUNT}, SIGNED, 403),
])
def test_nobody_else_can_ask_for_a_round(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, claims: dict | None,
                                         headers: dict, status: int) -> None:
    client, rounds = _scheduled(tmp_path, monkeypatch, claims)
    with client:
        assert client.post(housekeeping.PATH, headers=headers).status_code == status
        assert rounds == []


def test_without_a_scheduler_there_is_no_such_address_and_the_server_does_the_rounds(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rounds: list[str] = []
    monkeypatch.setattr(housekeeping, "run", lambda *parts, **options: rounds.append("round"))
    with TestClient(api.create_app(_settings(tmp_path))) as client:
        assert client.post(housekeeping.PATH, headers=SIGNED).status_code == 404
    assert rounds == ["round"]


def test_one_failing_part_does_not_stop_the_rest_of_a_round(monkeypatch: pytest.MonkeyPatch) -> None:
    done: list[str] = []

    class Scans:
        def tick(self) -> None:
            raise RuntimeError("Cloud Run is unreachable")

    class Uploads:
        def sweep(self) -> None:
            done.append("uploads")

    monkeypatch.setattr(housekeeping.retention, "sweep", lambda store: done.append("footage"))
    housekeeping.run(Scans(), None, Uploads())
    assert done == ["footage", "uploads"]


def test_scans_are_looked_at_every_round_but_deletion_only_every_ten_minutes(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, sweeps = [1000.0], []
    monkeypatch.setattr(housekeeping.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(housekeeping, "run", lambda *parts, sweep: sweeps.append(sweep))
    rounds = housekeeping.Rounds(None, None, None)
    for seconds in (0, 60, 599, 600, 660, 1200):
        clock[0] = 1000.0 + seconds
        rounds()
    assert sweeps == [True, False, False, True, False, True]


# ---------------------------------------------------------------- big files

@pytest.fixture
def video(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    from fastapi import FastAPI, Header

    monkeypatch.setattr(serving, "PART_BYTES", 8)
    monkeypatch.setattr(serving, "CHUNK_BYTES", 3)
    path = tmp_path / "proxy.mp4"
    path.write_bytes(bytes(range(20)))
    app = FastAPI()

    @app.get("/video")
    def get(range: str | None = Header(default=None)):  # noqa: A002 - the header's own name
        return serving.file_in_parts(path, "video/mp4", range)

    return TestClient(app)


@pytest.mark.parametrize(("asked", "sent", "said"), [
    ("bytes=0-3", range(0, 4), "bytes 0-3/20"),
    ("bytes=0-", range(0, 8), "bytes 0-7/20"),  # a shorter part than asked: the player asks for the rest
    ("bytes=10-99", range(10, 18), "bytes 10-17/20"),
    ("bytes=18-", range(18, 20), "bytes 18-19/20"),
    ("bytes=-5", range(15, 20), "bytes 15-19/20"),
    ("bytes=-500", range(0, 8), "bytes 0-7/20"),
])
def test_a_range_request_gets_that_part_in_small_pieces(video: TestClient, asked: str, sent: range,
                                                        said: str) -> None:
    reply = video.get("/video", headers={"Range": asked})
    assert reply.status_code == 206 and reply.headers["content-range"] == said
    assert reply.content == bytes(sent) and reply.headers["content-length"] == str(len(sent))


@pytest.mark.parametrize("asked", ["bytes=20-", "bytes=25-30", "bytes=-0"])
def test_a_part_that_is_not_there_is_said_to_be_so(video: TestClient, asked: str) -> None:
    reply = video.get("/video", headers={"Range": asked})
    assert reply.status_code == 416 and reply.headers["content-range"] == "bytes */20"


@pytest.mark.parametrize("asked", [None, "bytes=5-2", "bytes=0-1,4-5", "seconds=1-2", "bytes=-"])
def test_a_whole_file_is_streamed_without_giving_its_length_first(video: TestClient, asked: str | None) -> None:
    reply = video.get("/video", headers={"Range": asked} if asked else {})
    assert reply.status_code == 200 and reply.content == bytes(range(20))
    assert "content-length" not in reply.headers and reply.headers["accept-ranges"] == "bytes"


# ---------------------------------------------------------------- where it may run

CLOUD = {"firestore_project": "p", "upload_bucket": "b", "scheduler_account": ACCOUNT,
         "cloud_run_job": "projects/p/locations/europe-west2/jobs/scan", "auth_mode": "oidc",
         "provider_set": "google"}


@pytest.mark.parametrize(("changes", "message"), [
    ({"firestore_project": ""}, "RELEASE_ME_FIRESTORE_PROJECT"),
    ({"upload_bucket": "", "cloud_run_job": ""}, "RELEASE_ME_UPLOAD_BUCKET, RELEASE_ME_CLOUD_RUN_JOB"),
    ({"scheduler_account": ""}, "RELEASE_ME_SCHEDULER_ACCOUNT"),
    ({"auth_mode": "dev"}, "lets everyone in"),
    ({"provider_set": "mock"}, "invent demonstration results"),
    ({"provider_set": "local"}, "invent demonstration results"),
    ({}, "mounted bucket"),  # a folder inside the container itself
])
def test_it_refuses_to_run_on_cloud_run_where_it_would_lose_things(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changes: dict, message: str) -> None:
    monkeypatch.setenv("K_SERVICE", "release-me")
    monkeypatch.setattr(api, "_inside_the_container", lambda folder: True)
    with pytest.raises(ValueError, match=message):
        api._check_cloud_run(_settings(tmp_path, **{**CLOUD, **changes}))


def test_it_runs_there_with_its_folder_on_a_bucket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("K_SERVICE", "release-me")
    monkeypatch.setattr(api, "_inside_the_container", lambda folder: False)
    api._check_cloud_run(_settings(tmp_path, **CLOUD))


def test_a_folder_on_the_container_s_own_disk_is_recognised() -> None:
    assert api._inside_the_container(Path("/usr")) and not api._inside_the_container(Path("/proc"))
