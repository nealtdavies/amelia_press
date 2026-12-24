"""What the project and episode pages say about an episode, and the marks on its line."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from release_me.api import create_app
from release_me.models import ClearanceStatus, Finding, FindingType, Job, JobStatus, MediaInfo, Report, TimeRange
from release_me.pages import ASSETS
from release_me.review import Category, Decision, Reviewer, ReviewStore
from release_me.standing import standing
from release_me.storage import JobStore

ALEX = Reviewer(name="Alex Young", initials="AY")


def _job(status: JobStatus) -> Job:
    return Job(job_id="j1", title="One", status=status, video_filename="one.mp4")


def _finding(name: str, start: float, clearance=ClearanceStatus.UNCLEARED) -> Finding:
    return Finding(finding_id=name, finding_type=FindingType.LOGO, label=name, confidence=0.9, clearance=clearance,
                   appearances=[TimeRange(start_s=start, end_s=start + 1)])


@pytest.fixture
def reviewed(tmp_path: Path):
    jobs = JobStore(tmp_path)
    report = Report(job_id="j1", title="One", provider_set="mock", media=MediaInfo(duration_s=100, has_audio=True),
                    findings=[_finding("A", 25), _finding("B", 25.1), _finding("C", 250),
                              _finding("D", 60, ClearanceStatus.NOT_REQUIRED)])
    jobs.job_dir("j1").mkdir(parents=True)
    jobs.save_report(report)
    return report, ReviewStore(jobs)


@pytest.mark.parametrize("status, line, needs_you", [
    (JobStatus.AWAITING_PAYMENT, "off", True), (JobStatus.QUEUED, "scan", False), (JobStatus.PROCESSING, "scan", False),
    (JobStatus.FAILED, "off", True), (JobStatus.COMPLETE, "off", True)])  # complete, but its report has gone
def test_an_episode_without_a_report_says_what_to_do_next(status, line, needs_you) -> None:
    now = standing(_job(status))
    assert (now.line, now.needs_you, now.marks, now.signed_off) == (line, needs_you, (), False)
    assert standing(None).headline == "No video yet" and not standing(None).needs_you


def test_marks_show_only_what_is_waiting_and_stay_on_the_line(reviewed) -> None:
    report, store = reviewed
    now = standing(_job(JobStatus.COMPLETE), report, store.state(report))
    assert (now.headline, now.detail, now.line) == ("3 to check", "1 cleared", "found")
    assert now.marks == (25.0, 100.0)  # two at the same moment are one mark, and one past the end stops at the end


def test_it_follows_the_review_through_to_sign_off(reviewed) -> None:
    report, store = reviewed
    done = _job(JobStatus.COMPLETE)
    store.decide(report, "A", Decision.ACTION_REQUIRED, "Blur it", ALEX)
    now = standing(done, report, store.state(report))
    assert (now.headline, now.detail) == ("2 to check", "1 needs action")
    for name in "BC":
        store.decide(report, name, Decision.CLEARED, "Not a brand", ALEX)
    now = standing(done, report, store.state(report))
    assert (now.headline, now.needs_you, now.marks) == ("1 needs action", True, ())
    store.decide(report, "A", Decision.CLEARED, "Blurred", ALEX)
    assert standing(done, report, store.state(report)).headline == "Ready to sign off"
    for category in Category:
        store.sign_off(report, category, ALEX, confirm=True)
    now = standing(done, report, store.state(report))
    assert (now.headline, now.signed_off, now.needs_you) == ("Signed off", True, False)
    report.title = "Scanned again"
    store._jobs.save_report(report)
    now = standing(done, report, store.state(report))
    assert (now.headline, now.signed_off, now.needs_you) == ("Sign off again", False, True)


def test_the_brand_files_are_served_and_nothing_else_is() -> None:
    client = TestClient(create_app())
    for name, kind in ASSETS.items():
        reply = client.get(f"/assets/{name}")
        assert reply.status_code == 200 and reply.headers["content-type"] == kind and reply.content
        assert reply.headers["cache-control"].startswith("public")
    assert client.get("/assets/pages.py").status_code == client.get("/assets/..%2Fpages.py").status_code == 404
