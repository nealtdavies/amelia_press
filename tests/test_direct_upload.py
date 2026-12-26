"""Programmes sent by the browser straight to Google's storage, carried on after a dropped connection."""

import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fake_bucket import LONDON, FakeBucket
from test_projects import Person, Site

from release_me import api, upload_bucket
from release_me.config import Settings
from release_me.models import utcnow
from release_me.upload_bucket import BucketError, UploadBucket, urllib_send


class Cloud:
    """A site whose uploads go to the stand-in bucket, with one company, one project and one episode."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **settings: object) -> None:
        jobs = tmp_path / "mounted"
        self.bucket = FakeBucket(jobs)
        monkeypatch.setattr(upload_bucket, "urllib_send", self.bucket)
        monkeypatch.setattr(api, "server_account_token", lambda: lambda: "test-token")
        self.site = Site(tmp_path / "data", shared_jobs_dir=jobs, upload_bucket="release-me-footage", **settings)
        self.sam = self.site.person("Sam", "Acme")
        self.project = self.sam.project()
        self.episode = self.sam.post(f"{self.project}/episodes", data={"title": "Devon"}).url.path.rsplit("/", 1)[1]
        self.jobs = jobs

    def open(self, data: bytes, name: str = "devon.mp4", *, who: Person | None = None, **changes: object):
        fields = {"episode_id": self.episode, "filename": name, "size": len(data), "modified": 1700000000000}
        return (who or self.sam).post("/api/uploads", data={**fields, **changes})

    def finish(self, upload_id: str, who: Person | None = None):
        return (who or self.sam).post(f"/api/uploads/{upload_id}/complete")


@pytest.fixture()
def cloud(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Cloud:
    return Cloud(tmp_path, monkeypatch)


def test_a_dropped_upload_carries_on_and_becomes_a_priced_job(cloud, sample_video) -> None:
    data = sample_video.read_bytes()
    opened = cloud.open(data).json()
    assert opened["received"] == 0 and opened["url"].startswith("https://storage.example/session/")
    assert cloud.bucket.sessions["1"]["origin"] == Settings.from_env().base_url
    assert (cloud.jobs / opened["upload_id"]).is_dir()  # so the file has a folder to appear in

    assert cloud.bucket.arrive(opened["url"], data[:1000]) == 308
    assert cloud.finish(opened["upload_id"]).status_code == 409  # not all there yet
    assert "did not finish" in cloud.sam.get(f"/episodes/{cloud.episode}").text
    again = cloud.open(data).json()  # the same file chosen again, after a closed tab say
    assert again == {**opened, "received": 1000}

    assert cloud.bucket.arrive(again["url"], data[1000:]) == 200
    done = cloud.finish(opened["upload_id"])
    job = done.json()
    assert done.status_code == 201 and job["job_id"] == opened["upload_id"]
    assert job["status"] == "awaiting_payment" and job["title"] == "Devon" and job["video_filename"] == "devon.mp4"
    assert (cloud.jobs / job["job_id"] / "source.mp4").read_bytes() == data
    page = cloud.sam.get(f"/episodes/{cloud.episode}").text
    assert "did not finish" not in page and "data-direct" in page
    assert cloud.finish(opened["upload_id"]).json()["job_id"] == job["job_id"]  # asked twice: same answer


def test_a_different_file_or_an_ended_session_starts_again(cloud, sample_video) -> None:
    data = sample_video.read_bytes()
    first = cloud.open(data).json()
    second = cloud.open(data, "devon-v2.mp4").json()
    assert second["upload_id"] != first["upload_id"] and cloud.bucket.sessions["1"]["cancelled"]
    assert not (cloud.jobs / first["upload_id"]).exists()
    cloud.bucket.sessions["2"]["cancelled"] = True  # Google ends a session after a week
    third = cloud.open(data, "devon-v2.mp4").json()
    assert third["upload_id"] != second["upload_id"] and third["received"] == 0


def test_only_the_company_can_open_or_finish_its_uploads(cloud, sample_video) -> None:
    data = sample_video.read_bytes()
    opened = cloud.open(data).json()
    other = cloud.site.person("Mo", "Other Co")
    assert cloud.open(data, who=other).status_code == 404
    assert cloud.finish(opened["upload_id"], who=other).status_code == 404
    cloud.bucket.arrive(opened["url"], data)
    cloud.finish(opened["upload_id"])
    assert cloud.finish(opened["upload_id"], who=other).status_code == 404
    assert cloud.open(data).status_code == 200  # priced but not paid for: the programme can still be replaced


@pytest.mark.parametrize(("changes", "status"), [({"filename": "notes.txt"}, 415), ({"size": 0}, 400),
                                                 ({"size": 10**12}, 413)])
def test_what_cannot_be_taken_is_refused_before_it_is_sent(cloud, changes, status) -> None:
    assert cloud.open(b"x" * 10, **changes).status_code == status
    assert not cloud.bucket.sessions


@pytest.mark.parametrize("wrong", ["size", "content"])
def test_a_file_that_is_not_what_was_chosen_is_removed(cloud, wrong) -> None:
    data = b"this is not a programme" * 100
    opened = cloud.open(data).json()
    cloud.bucket.arrive(opened["url"], data)
    if wrong == "size":
        (cloud.jobs / opened["upload_id"] / "source.mp4").write_bytes(data[:-1])
    reply = cloud.finish(opened["upload_id"])
    assert reply.status_code == 422
    assert not (cloud.jobs / opened["upload_id"]).exists()
    assert cloud.finish(opened["upload_id"]).status_code == 404


def test_an_upload_left_for_a_day_is_removed(cloud) -> None:
    opened = cloud.open(b"x" * 100).json()
    cloud.bucket.arrive(opened["url"], b"x" * 10)
    direct = cloud.site.app.state.direct_uploads
    direct.sweep(utcnow() + timedelta(hours=23))
    assert not cloud.bucket.sessions["1"]["cancelled"]
    direct.sweep(utcnow() + timedelta(hours=25))
    assert cloud.bucket.sessions["1"]["cancelled"] and not (cloud.jobs / opened["upload_id"]).exists()
    assert cloud.finish(opened["upload_id"]).status_code == 404


def test_deleting_the_episode_removes_its_upload(cloud) -> None:
    opened = cloud.open(b"x" * 100).json()
    assert cloud.sam.post(f"/episodes/{cloud.episode}/delete").status_code == 200
    assert cloud.bucket.sessions["1"]["cancelled"] and not (cloud.jobs / opened["upload_id"]).exists()


def test_without_a_bucket_uploads_come_through_the_website(tmp_path: Path) -> None:
    sam = Site(tmp_path).person("Sam", "Acme")
    assert sam.post("/api/uploads", data={"episode_id": "x", "filename": "a.mp4", "size": 1}).status_code == 404
    project = sam.project()
    assert "data-direct" not in sam.get(project).text


@pytest.mark.parametrize(("change", "said"), [
    ({"location": "EUROPE-WEST1"}, "not in London"),
    ({"softDeletePolicy": {"retentionDurationSeconds": "604800"}}, "soft delete"),
    ({"versioning": {"enabled": True}}, "versioning"),
    ({"retentionPolicy": {"retentionPeriod": "60"}}, "retention policy"),
    ({"iamConfiguration": {}}, "public access"),
])
def test_a_bucket_that_would_break_a_promise_is_refused(tmp_path: Path, change, said) -> None:
    bucket = UploadBucket("release-me-footage", lambda: "test-token",
                          send=FakeBucket(tmp_path, settings={**LONDON, **change}))
    with pytest.raises(BucketError, match=said):
        bucket.check()


def test_the_server_does_not_start_half_set_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="RELEASE_ME_JOBS_DIR"):
        Site(tmp_path, upload_bucket="release-me-footage")
    elsewhere = "projects/demo/locations/europe-west1/jobs/release-me-scan"
    monkeypatch.setattr(api, "server_account_token", lambda: lambda: "test-token")
    with pytest.raises(ValueError, match="London"):
        Cloud(tmp_path, monkeypatch, cloud_run_job=elsewhere)


def test_an_unfinished_reply_from_google_is_not_followed_as_a_redirect() -> None:
    """A real request over HTTP: 308 comes back to the caller with its Range header."""
    class Handler(BaseHTTPRequestHandler):
        def do_PUT(self) -> None:  # noqa: N802 - the name the standard library calls
            seen.append((self.headers.get("Content-Range"), self.headers.get("Content-Length")))
            self.send_response(308)
            self.send_header("Range", "bytes=0-41")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    seen: list[tuple[str | None, str | None]] = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/session"
        assert UploadBucket("release-me-footage", lambda: "t", send=urllib_send).received(url, 100) == 42
        assert seen == [("bytes */100", "0")]
    finally:
        server.shutdown()
        server.server_close()
