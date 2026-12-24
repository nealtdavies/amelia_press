"""Review copy and the review endpoints, end to end through the HTTP API."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from release_me.api import create_app
from release_me.config import Settings
from release_me.models import Report
from release_me.review import CATEGORY_LABELS, Category, category_of

WHO = {"name": "Alex Reviewer", "initials": "AR"}


def _client(tmp_path: Path, **overrides) -> TestClient:
    base = Settings.from_env()
    return TestClient(create_app(Settings(**{**base.__dict__, "data_dir": tmp_path, **overrides})))


def _run_job(client: TestClient, video: Path, releases: Path) -> str:
    with video.open("rb") as v, releases.open("rb") as r:
        job = client.post("/api/jobs", data={"title": "Market Day"},
                          files={"video": ("show.mp4", v, "video/mp4"),
                                 "releases": ("releases.csv", r, "text/csv")}).json()
    client.post(f"/api/jobs/{job['job_id']}/checkout")
    assert client.get(f"/api/jobs/{job['job_id']}").json()["status"] == "complete"
    return job["job_id"]


@pytest.fixture()
def job(tmp_path: Path, sample_video: Path, sample_releases: Path) -> tuple[TestClient, str, Report]:
    client = _client(tmp_path)
    job_id = _run_job(client, sample_video, sample_releases)
    report = Report.model_validate(client.get(f"/api/jobs/{job_id}/report").json())
    return client, job_id, report


def test_review_copy_is_kept_after_the_master_is_deleted(job, tmp_path: Path) -> None:
    client, job_id, _ = job
    job_dir = tmp_path / "jobs" / job_id
    assert not list(job_dir.glob("source.*")) and (job_dir / "proxy.mp4").is_file()
    resp = client.get(f"/api/jobs/{job_id}/proxy")
    assert resp.status_code == 200 and resp.headers["content-type"] == "video/mp4"
    assert resp.content[4:8] == b"ftyp"  # an MP4 container


def test_review_copy_supports_range_requests(job) -> None:
    client, job_id, _ = job
    full = client.get(f"/api/jobs/{job_id}/proxy")
    part = client.get(f"/api/jobs/{job_id}/proxy", headers={"Range": "bytes=0-99"})
    assert part.status_code == 206 and part.content == full.content[:100]
    assert part.headers["content-range"] == f"bytes 0-99/{len(full.content)}"


def test_review_copy_can_be_switched_off(tmp_path: Path, sample_video: Path,
                                         sample_releases: Path) -> None:
    client = _client(tmp_path, keep_proxy=False)
    job_id = _run_job(client, sample_video, sample_releases)
    assert client.get(f"/api/jobs/{job_id}/proxy").status_code == 404
    assert client.get(f"/jobs/{job_id}/report").status_code == 200  # page still works


def test_unknown_job_has_no_proxy_or_review(tmp_path: Path) -> None:
    client = _client(tmp_path)
    for url in ("/api/jobs/nope/proxy", "/api/jobs/nope/review"):
        assert client.get(url).status_code == 404


def test_review_starts_unsigned_with_counts_that_add_up(job) -> None:
    client, job_id, report = job
    state = client.get(f"/api/jobs/{job_id}/review").json()
    ov = state["overview"]
    assert ov["total"] == len(report.findings) > 0 and ov["complete"] is False
    assert [c["category"] for c in ov["categories"]] == [c.value for c in Category]
    assert sum(c["total"] for c in ov["categories"]) == ov["total"]
    assert ov["action_required"] + ov["needs_review"] + ov["cleared"] == ov["total"]
    assert len(ov["report_sha256"]) == 64 and state["audit"] == []


def test_signing_everything_through_the_api_completes_the_review(job) -> None:
    client, job_id, report = job
    base = f"/api/jobs/{job_id}/review"
    state = client.get(base).json()
    # Signing is refused while anything is unresolved.
    unresolved = next(c for c in state["overview"]["categories"]
                      if c["action_required"] + c["needs_review"])
    refused = client.post(f"{base}/signoffs", json={
        "category": unresolved["category"], "confirm": True, "reviewer": WHO})
    assert refused.status_code == 409 and "not yet cleared" in refused.json()["detail"]
    # Clear every finding, as a reviewer would, with a note.
    for finding in report.findings:
        resp = client.post(f"{base}/decisions", json={
            "finding_ids": [finding.finding_id], "decision": "cleared",
            "note": "Checked against the paperwork.", "reviewer": WHO})
        assert resp.status_code == 200, resp.text
    for category in Category:
        resp = client.post(f"{base}/signoffs", json={
            "category": category.value, "confirm": True, "reviewer": WHO})
        assert resp.status_code == 200, resp.text
    final = resp.json()
    assert final["overview"]["complete"] is True
    assert final["overview"]["action_required"] == final["overview"]["needs_review"] == 0
    signed = {c["category"]: c["signoff"]["initials"] for c in final["overview"]["categories"]}
    assert signed == {c.value: "AR" for c in Category}
    assert [e["action"] for e in final["audit"]].count("signoff") == len(Category)


def test_error_statuses(job) -> None:
    client, job_id, report = job
    base = f"/api/jobs/{job_id}/review"
    fid = report.findings[0].finding_id
    post = client.post
    assert post(f"{base}/decisions", json={"finding_ids": ["F999"], "decision": "cleared",
                                           "note": "x", "reviewer": WHO}).status_code == 404
    assert post(f"{base}/decisions", json={"finding_ids": [fid], "decision": "action_required",
                                           "note": "", "reviewer": WHO}).status_code == 422
    assert post(f"{base}/decisions", json={"finding_ids": [fid], "decision": "maybe",
                                           "note": "x", "reviewer": WHO}).status_code == 422
    assert post(f"{base}/decisions", json={"finding_ids": [fid], "decision": "cleared", "note": "x",
                                           "reviewer": {"name": "A", "initials": "1"}}
                ).status_code == 422
    assert post(f"{base}/signoffs", json={"category": "logos", "confirm": False,
                                          "reviewer": WHO}).status_code == 422
    assert post(f"{base}/reopen", json={"category": "logos", "reason": "x",
                                        "reviewer": WHO}).status_code == 409


def test_reopening_allows_a_changed_decision_and_is_audited(job) -> None:
    client, job_id, report = job
    base = f"/api/jobs/{job_id}/review"
    member = next(f for f in report.findings if category_of(f) is not Category.CHILDREN)
    cat = category_of(member)
    for f in report.findings:
        if category_of(f) is cat:
            client.post(f"{base}/decisions", json={"finding_ids": [f.finding_id],
                        "decision": "cleared", "note": "ok", "reviewer": WHO})
    assert client.post(f"{base}/signoffs", json={"category": cat.value, "confirm": True,
                                                 "reviewer": WHO}).status_code == 200
    locked = client.post(f"{base}/decisions", json={"finding_ids": [member.finding_id],
                         "decision": "action_required", "note": "second thoughts", "reviewer": WHO})
    assert locked.status_code == 409 and CATEGORY_LABELS[cat] in locked.json()["detail"]
    assert client.post(f"{base}/reopen", json={"category": cat.value, "reason": "New info",
                                               "reviewer": WHO}).status_code == 200
    assert client.post(f"{base}/decisions", json={"finding_ids": [member.finding_id],
                       "decision": "action_required", "note": "second thoughts",
                       "reviewer": WHO}).status_code == 200
    actions = [e["action"] for e in client.get(base).json()["audit"]]
    assert actions[-3:] == ["signoff", "reopen", "decision"]


def _people(report: Report) -> list[str]:
    return [f.finding_id for f in report.findings if f.finding_type.value == "person"]


def test_merging_two_people_through_the_api_changes_the_page_pdf_and_blur_list(job) -> None:
    client, job_id, report = job
    people = _people(report)
    if len(people) < 2:
        pytest.skip("the sample programme has fewer than two people")
    keep, absorb = people[0], people[1]

    refused = client.post(f"/api/jobs/{job_id}/review/merges",
                          json={"keep_id": keep, "absorb_id": absorb, "reason": "", "reviewer": WHO})
    assert refused.status_code == 422

    resp = client.post(f"/api/jobs/{job_id}/review/merges",
                       json={"keep_id": keep, "absorb_id": absorb, "reason": "same man", "reviewer": WHO})
    assert resp.status_code == 200 and resp.json()["merges"] == {absorb: keep}
    assert absorb not in resp.json()["categories"]  # the review counts the merged view

    # the stored report is untouched, the page and blur list are merged
    assert absorb in [f["finding_id"] for f in client.get(f"/api/jobs/{job_id}/report").json()["findings"]]
    assert {r["finding_id"] for r in client.get(f"/api/jobs/{job_id}/redactions").json()["rows"]}.isdisjoint({absorb})
    assert client.get(f"/jobs/{job_id}/report").status_code == 200
    assert client.get(f"/api/jobs/{job_id}/report.pdf").content.startswith(b"%PDF")

    back = client.post(f"/api/jobs/{job_id}/review/unmerge",
                       json={"finding_id": absorb, "reason": "no, two men", "reviewer": WHO})
    assert back.status_code == 200 and back.json()["merges"] == {}
    assert absorb in back.json()["categories"]


def test_unmerging_something_never_merged_is_a_404(job) -> None:
    client, job_id, report = job
    resp = client.post(f"/api/jobs/{job_id}/review/unmerge",
                       json={"finding_id": "nope", "reason": "x", "reviewer": WHO})
    assert resp.status_code == 404


def test_one_decision_can_cover_many_findings(job) -> None:
    client, job_id, report = job
    base = f"/api/jobs/{job_id}/review"
    ids = [f.finding_id for f in report.findings]
    assert len(ids) > 3
    body = {"finding_ids": [*ids, ids[0]], "decision": "cleared", "note": "Forms held", "reviewer": WHO}
    state = client.post(f"{base}/decisions", json=body).json()
    assert set(state["decisions"]) == set(ids) and {d["note"] for d in state["decisions"].values()} == {"Forms held"}
    assert state["overview"]["cleared"] == len(ids)
    assert [e["target"] for e in state["audit"]] == [", ".join(ids)]  # one entry, naming each finding once


def test_a_decision_on_many_is_all_or_nothing(job) -> None:
    client, job_id, report = job
    base = f"/api/jobs/{job_id}/review"
    ids = [f.finding_id for f in report.findings]

    def refused(finding_ids: list[str], note: str = "ok") -> int:
        before = client.get(base).json()
        status = client.post(f"{base}/decisions", json={
            "finding_ids": finding_ids, "decision": "cleared", "note": note, "reviewer": WHO}).status_code
        assert client.get(base).json() == before
        return status

    assert refused([*ids, "F999"]) == 404
    assert refused(ids, note="") == 422  # some of them cannot be cleared without a reason
    assert refused([]) == 422


def test_a_signed_category_refuses_a_decision_that_reaches_into_it(job) -> None:
    client, job_id, report = job
    base = f"/api/jobs/{job_id}/review"
    cat = category_of(report.findings[0])
    mine = [f.finding_id for f in report.findings if category_of(f) is cat]
    rest = [f.finding_id for f in report.findings if category_of(f) is not cat]
    body = {"decision": "cleared", "note": "ok", "reviewer": WHO}
    client.post(f"{base}/decisions", json={"finding_ids": mine, **body})
    client.post(f"{base}/signoffs", json={"category": cat.value, "confirm": True, "reviewer": WHO})
    assert client.post(f"{base}/decisions", json={"finding_ids": [*rest, mine[0]], **body}).status_code == 409
    assert set(client.get(base).json()["decisions"]) == set(mine)


def test_close_ups_are_small_and_only_for_frames_that_exist(job) -> None:
    client, job_id, _ = job
    base = f"/api/jobs/{job_id}/frames"
    whole = client.get(f"{base}/0")
    part = client.get(f"{base}/0/close-up", params={"x": 0.25, "y": 0.25, "w": 0.5, "h": 0.5})
    assert part.status_code == 200 and part.headers["content-type"] == "image/jpeg"
    assert part.headers["cache-control"].startswith("private") and part.content != whole.content
    assert client.get(f"{base}/9999/close-up", params={"x": 0, "y": 0, "w": 1, "h": 1}).status_code == 404
    for bad in ({"x": -1}, {"w": 0}, {"h": 2}, {"y": "nan"}):
        assert client.get(f"{base}/0/close-up", params={"x": 0, "y": 0, "w": 1, "h": 1, **bad}).status_code == 422
