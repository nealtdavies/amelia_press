"""The video and pictures go after the project's 1 to 3 days; the report and sign-offs stay."""

import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_projects import Site

from release_me import retention
from release_me.models import Job, JobStatus, utcnow
from release_me.storage import JobStore


@pytest.fixture()
def site(tmp_path: Path) -> Site:
    return Site(tmp_path)


def _change(store: JobStore, job_id: str, **changes: object) -> Job:
    job = store.get(job_id)
    assert job is not None
    return store.save(job.model_copy(update=changes))


def _footage(store: JobStore, job_id: str) -> list[str]:
    """Everything in the job's folder that is not a written record."""
    return sorted(p.name for p in store.job_dir(job_id).iterdir() if p.name not in ("report.json", "review.json"))


def test_a_finished_scan_says_when_its_footage_goes_and_the_project_chooses_how_long(site, sample_video) -> None:
    sam = site.person("Sam", "Acme")
    project = sam.project()
    store = JobStore(site.data_dir)
    episode = sam.episode(project)
    job = sam.scan(episode, sample_video)
    saved = store.get(job)
    assert saved is not None and saved.footage_days == 3 and saved.footage_until is not None
    assert timedelta(days=3) - timedelta(minutes=5) < saved.footage_until - utcnow() <= timedelta(days=3)
    for page in (episode, f"/jobs/{job}/report"):
        assert f"will be deleted on {retention.when_words(saved.footage_until)}" in sam.get(page).text

    choice = {"logos": "standard", "people": "standard", "places": "standard"}
    assert sam.post(f"{project}/settings", data={**choice, "footage_days": "4"}).status_code == 422
    assert sam.post(f"{project}/settings", data={**choice, "footage_days": "1"}).status_code == 200
    second = store.get(sam.scan(sam.episode(project, "Episode 2"), sample_video))
    assert second is not None and second.footage_days == 1 and second.footage_until is not None
    assert second.footage_until - utcnow() <= timedelta(days=1)
    first = store.get(job)
    assert first is not None and first.footage_days == 3  # a change applies to uploads made afterwards


def test_at_the_deadline_the_footage_is_deleted_and_the_report_stays(site, sample_video) -> None:
    sam = site.person("Sam", "Acme")
    episode = sam.episode(sam.project())
    job = sam.scan(episode, sample_video)
    store = JobStore(site.data_dir)
    saved = store.get(job)
    assert saved is not None and saved.footage_until is not None
    before = sam.get(f"/api/jobs/{job}/report").json()
    decided = sam.post(f"/api/jobs/{job}/review/decisions", json={
        "finding_ids": [before["findings"][0]["finding_id"]], "decision": "cleared", "note": "Release on file",
        "reviewer": {"name": "Sam", "initials": "SM"}})
    assert decided.status_code == 200
    reviewed = sam.get(f"/api/jobs/{job}/review").json()
    assert reviewed["decisions"]
    assert _footage(store, job) == ["frames", "proxy.mp4"]  # the upload and its sound went when the scan ended
    assert sam.get(f"/api/jobs/{job}/proxy").status_code == 200

    retention.sweep(store, saved.footage_until - timedelta(seconds=1))
    assert _footage(store, job) == ["frames", "proxy.mp4"]
    retention.sweep(store, saved.footage_until)
    assert _footage(store, job) == []
    after = store.get(job)
    assert after is not None and after.footage_removed and after.status is JobStatus.COMPLETE

    assert sam.get(f"/api/jobs/{job}/report").json() == before
    assert sam.get(f"/api/jobs/{job}/review").json() == reviewed  # the decision is still recorded
    assert sam.get(f"/api/jobs/{job}/proxy").status_code == 404
    assert sam.get(f"/api/jobs/{job}/frames/0").status_code == 404
    page = sam.get(f"/jobs/{job}/report").text
    assert "The video and pictures were deleted on" in page
    assert 'id="player"' not in page and 'id="still"' not in page
    pdf = sam.get(f"/api/jobs/{job}/report.pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert "were deleted on" in sam.get(episode).text


def test_anything_but_the_written_records_is_deleted(tmp_path: Path) -> None:
    folder = tmp_path / "job"
    for name in ("report.json", "review.json", "releases.csv", "proxy.mp4", "source.mov", "something-new.bin",
                 "frames/frame_000000.jpg", "masked/every_face/masked_000001.jpg"):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(b"x")
    retention.remove_footage(folder)
    assert sorted(p.name for p in folder.iterdir()) == ["releases.csv", "report.json", "review.json"]
    retention.remove_footage(tmp_path / "never-made")


def test_footage_that_is_due_is_not_shown_even_before_it_is_swept(site, sample_video) -> None:
    sam = site.person("Sam", "Acme")
    job = sam.scan(sam.episode(sam.project()), sample_video)
    store = JobStore(site.data_dir)
    _change(store, job, footage_until=utcnow() - timedelta(seconds=1))
    assert _footage(store, job)  # still on disk
    for part in ("proxy", "frames/0", "frames/0/close-up?x=0&y=0&w=0.5&h=0.5"):
        assert sam.get(f"/api/jobs/{job}/{part}").status_code == 404, part
    assert "were deleted on" in sam.get(f"/jobs/{job}/report").text


def test_an_upload_nobody_starts_is_removed_after_a_day(site, sample_video) -> None:
    sam = site.person("Sam", "Acme")
    episode = sam.episode(sam.project())
    job = sam.upload(episode, sample_video).json()["job_id"]
    store = JobStore(site.data_dir)
    saved = store.get(job)
    assert saved is not None
    retention.sweep(store, saved.created_at + timedelta(hours=23, minutes=59))
    assert store.get(job) is not None and store.job_dir(job).is_dir()
    retention.sweep(store, saved.created_at + timedelta(hours=24))
    assert store.get(job) is None and not store.job_dir(job).exists()
    assert sam.upload(episode, sample_video).status_code == 201  # the episode takes another upload


@pytest.mark.parametrize("status", [JobStatus.QUEUED, JobStatus.PROCESSING])
def test_a_scan_in_hand_is_never_touched(tmp_path: Path, status: JobStatus) -> None:
    store = JobStore(tmp_path)
    long_ago = utcnow() - timedelta(days=30)
    store.save(Job(job_id="j1", title="Ep", status=status, video_filename="ep.mp4", created_at=long_ago))
    store.job_dir("j1").mkdir(parents=True)
    (store.job_dir("j1") / "source.mp4").write_bytes(b"x")
    retention.sweep(store)
    assert store.get("j1") is not None and _footage(store, "j1") == ["source.mp4"]


def test_a_finished_scan_without_a_date_is_given_one(tmp_path: Path) -> None:
    store = JobStore(tmp_path)
    store.save(Job(job_id="j1", title="Ep", status=JobStatus.COMPLETE, video_filename="ep.mp4", footage_days=2))
    now = utcnow()
    retention.sweep(store, now)
    saved = store.get("j1")
    assert saved is not None and saved.footage_until == now + timedelta(days=2) and not saved.footage_removed


def test_one_job_that_fails_does_not_stop_the_sweep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                    caplog: pytest.LogCaptureFixture) -> None:
    store = JobStore(tmp_path)
    for name in ("j1", "j2"):
        store.save(Job(job_id=name, title="Ep", status=JobStatus.COMPLETE, video_filename="ep.mp4",
                       footage_until=utcnow() - timedelta(days=1)))
    removed: list[str] = []

    def remove(folder: Path) -> None:
        if folder.name == "j1":
            raise OSError("the disk said no")
        removed.append(folder.name)

    monkeypatch.setattr(retention, "remove_footage", remove)
    retention.sweep(store)
    first, second = store.get("j1"), store.get("j2")
    assert removed == ["j2"] and first is not None and not first.footage_removed
    assert second is not None and second.footage_removed and "j1" in caplog.text


def test_the_website_sweeps_as_soon_as_it_starts(site, sample_video) -> None:
    sam = site.person("Sam", "Acme")
    job = sam.scan(sam.episode(sam.project()), sample_video)
    store = JobStore(site.data_dir)
    _change(store, job, footage_until=utcnow() - timedelta(seconds=1))
    with TestClient(site.app):
        for _ in range(100):
            if not _footage(store, job):
                break
            time.sleep(0.05)
    assert _footage(store, job) == []


def test_the_date_is_given_in_uk_time() -> None:
    assert retention.when_words(datetime.fromisoformat("2027-07-01T23:30:00+00:00")) == (
        "Friday 2 July at 00:30 (UK time)")
    assert retention.when_words(datetime.fromisoformat("2027-01-05T09:05:00+00:00")) == (
        "Tuesday 5 January at 09:05 (UK time)")
