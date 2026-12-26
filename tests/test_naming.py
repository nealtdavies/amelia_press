"""Names with no photo: the typed list, and the reviewer saying who somebody is."""

from pathlib import Path

import pytest

from release_me.db import SqliteDatabase
from release_me.models import (Box, ClearanceStatus, Finding, FindingType, MediaInfo, ReleaseRecord, Report, RuleFlag,
                               Severity, TimeRange)
from release_me.naming import NameListError, parse_names
from release_me.pdf import render_pdf_html
from release_me.projects import ProjectStore
from release_me.review import Bucket, Category, Decision, Reviewer, ReviewError, ReviewStore
from release_me.storage import JobStore
from tests.test_projects import Site, _forms

ME = Reviewer(name="Alex Reviewer", initials="AR")
ANGELA = ReleaseRecord(release_id="N-1", full_name="Angela Smith")
AGE = RuleFlag(rule_id="HSE-04", severity=Severity.WARN, message="Confirm they are 18 or over")
CHILD = RuleFlag(rule_id="HSE-01", severity=Severity.HIGH, message="Treated as a child")


def _person(fid: str, *flags: RuleFlag, **attributes: str) -> Finding:
    return Finding(finding_id=fid, finding_type=FindingType.PERSON, label=f"Unidentified person {fid}", confidence=.9,
                   clearance=ClearanceStatus.UNCLEARED, flags=list(flags), attributes=attributes,
                   appearances=[TimeRange(start_s=1, end_s=4)], boxes=[Box(t_s=1, x=.1, y=.1, w=.2, h=.2)])


@pytest.fixture()
def scan(tmp_path: Path) -> tuple[ReviewStore, Report]:
    store = JobStore(tmp_path)
    report = Report(job_id="00000000-0000-4000-8000-000000000001", title="Market Day", provider_set="mock",
                    media=MediaInfo(duration_s=60, has_audio=True), unmatched_releases=[ANGELA],
                    findings=[_person("P1"), _person("P2"), _person("P3", AGE), _person("P4", CHILD),
                              _person("P5", grouped="12"),
                              Finding(finding_id="L1", finding_type=FindingType.LOGO, label="Acme", confidence=.9,
                                      clearance=ClearanceStatus.NEEDS_REVIEW, appearances=[])])
    store.job_dir(report.job_id).mkdir(parents=True)
    store.save_report(report)
    return ReviewStore(store), report


def _seen(reviews: ReviewStore, report: Report) -> dict[str, Finding]:
    return {f.finding_id: f for f in reviews.effective(report).findings}


# ---- the typed list
def test_a_list_is_one_person_a_line_with_an_optional_role_and_age() -> None:
    names = parse_names("Angela Smith\n\n  Sam   Green , farmer, 42\nJo Lee, 15\nangela smith\n", "abcdef0123", [])
    assert [(r.full_name, r.profession, r.age, r.is_minor, r.signed) for r in names] == [
        ("Angela Smith", None, None, False, True), ("Sam Green", "farmer", 42, False, True),
        ("Jo Lee", None, 15, True, True)]
    assert len({r.release_id for r in names}) == 3
    more = parse_names("Pat Brown", "abcdef0123", names[1:])  # after one was removed, numbers are still not reused
    assert len({r.release_id for r in more}) == 3


@pytest.mark.parametrize("typed", ["", "  \n", "7", "?", "Sam, 12, 42", "Sam, 400", "x" * 200])
def test_a_list_that_makes_no_sense_is_refused(typed: str) -> None:
    with pytest.raises(NameListError):
        parse_names(typed, "abcdef0123", [])


# ---- naming somebody in the review
def test_naming_clears_a_person_and_records_who_said_so(scan) -> None:
    reviews, report = scan
    assert reviews.name(report, ["P1"], ANGELA, ME) == "P1"
    person, state = _seen(reviews, report)["P1"], reviews.state(report)
    assert person.label == "Angela Smith" and person.release_match.release_id == "N-1"
    assert person.attributes["named_by"] == "Alex Reviewer"
    assert "Named by Alex Reviewer" in person.release_match.evidence[0].detail
    assert state.decisions["P1"].decision is Decision.CLEARED and state.buckets["P1"] is Bucket.CLEARED
    assert [e.action for e in state.audit] == ["name", "decision"]
    assert reviews.effective(report).unmatched_releases == []
    assert report.findings[0].label == "Unidentified person P1"  # what the scan found is never changed
    assert "named by Alex Reviewer" in render_pdf_html(reviews.effective(report), state, report.generated_at)


def test_several_pictures_given_one_name_become_one_person(scan) -> None:
    reviews, report = scan
    reviews.name(report, ["P1"], ANGELA, ME)
    assert reviews.name(report, ["P2"], ANGELA, ME) == "P1"
    seen = _seen(reviews, report)
    assert "P2" not in seen and len(seen["P1"].boxes) == 2 and seen["P1"].label == "Angela Smith"


def test_a_name_never_settles_an_age_question(scan) -> None:
    reviews, report = scan
    reviews.name(report, ["P3"], ANGELA, ME)
    assert reviews.state(report).buckets["P3"] is Bucket.NEEDS_REVIEW
    assert [f.rule_id for f in _seen(reviews, report)["P3"].flags] == ["HSE-04"]
    grown = ANGELA.model_copy(update={"release_id": "N-2", "age": 42})
    reviews.name(report, ["P3"], grown, ME)  # a release that states an adult age does
    assert reviews.state(report).buckets["P3"] is Bucket.CLEARED
    reviews.name(report, ["P4"], ANGELA.model_copy(update={"release_id": "N-3", "age": 42}), ME)
    state = reviews.state(report)  # but somebody who looks like a child stays one until a person clears it
    assert state.categories["P4"] is Category.CHILDREN and state.buckets["P4"] is Bucket.NEEDS_REVIEW


def test_a_child_release_moves_the_person_to_children(scan) -> None:
    reviews, report = scan
    reviews.name(report, ["P1"], ANGELA.model_copy(update={"age": 15, "is_minor": True}), ME)
    state = reviews.state(report)
    assert state.categories["P1"] is Category.CHILDREN and state.buckets["P1"] is Bucket.NEEDS_REVIEW


def test_an_unsigned_release_names_but_does_not_clear(scan) -> None:
    reviews, report = scan
    reviews.name(report, ["P1"], ANGELA.model_copy(update={"signed": False}), ME)
    assert _seen(reviews, report)["P1"].clearance is ClearanceStatus.UNCLEARED
    assert reviews.state(report).buckets["P1"] is Bucket.NEEDS_REVIEW


def test_a_name_can_be_taken_off_and_changed(scan) -> None:
    reviews, report = scan
    reviews.name(report, ["P1"], ANGELA, ME)
    reviews.unname(report, "P1", ME)
    state = reviews.state(report)
    assert _seen(reviews, report)["P1"].label == "Unidentified person P1" and "P1" not in state.decisions
    with pytest.raises(ReviewError):
        reviews.unname(report, "P1", ME)
    reviews.name(report, ["P1"], ANGELA, ME)
    reviews.name(report, ["P1"], ReleaseRecord(release_id="N-9", full_name="Pat Brown"), ME)
    assert _seen(reviews, report)["P1"].label == "Pat Brown"


def test_two_people_with_different_names_cannot_be_joined(scan) -> None:
    reviews, report = scan
    reviews.name(report, ["P1"], ANGELA, ME)
    reviews.name(report, ["P2"], ReleaseRecord(release_id="N-9", full_name="Pat Brown"), ME)
    with pytest.raises(ReviewError, match="Angela Smith and Pat Brown"):
        reviews.merge(report, "P1", "P2", "same hat", ME)


@pytest.mark.parametrize("ids", [["L1"], ["P5"], ["P1", "L1"], ["nope"]])
def test_only_one_real_person_can_be_named(scan, ids) -> None:
    reviews, report = scan
    with pytest.raises(ReviewError):
        reviews.name(report, ids, ANGELA, ME)
    assert reviews.state(report).audit == []  # all or nothing


def test_nobody_is_named_in_a_signed_section(scan) -> None:
    reviews, report = scan
    for fid in ("P1", "P2", "P3", "P5"):
        reviews.decide(report, fid, Decision.CLEARED, "Signed release held", ME)
    reviews.sign_off(report, Category.PEOPLE, ME, confirm=True)
    with pytest.raises(ReviewError, match="signed off"):
        reviews.name(report, ["P1"], ANGELA, ME)
    with pytest.raises(ReviewError, match="signed off"):  # a child's name would move them out of it
        reviews.name(report, ["P4", "P1"], ANGELA, ME)
    assert reviews.state(report).buckets["P1"] is Bucket.CLEARED


# ---- through the site
def _projects(tmp_path: Path) -> ProjectStore:
    return ProjectStore(SqliteDatabase(tmp_path), tmp_path)


def test_names_typed_for_an_episode_are_offered_in_its_review(tmp_path, sample_video) -> None:
    site = Site(tmp_path)
    ann, bob = site.person("Ann", "Acme"), site.person("Bob", "Other")
    project = ann.project()
    episode, other = ann.episode(project), ann.episode(project, "Episode 2")
    ann.post(f"{project}/names", data={"names": "Pat Presenter"})
    page = ann.post(f"{episode}/names", data={"names": "Angela Smith\nSam Brown, farmer, 42"})
    assert page.url.path == episode and "2 names typed in" in page.text
    assert "Sam Brown" not in ann.get(other).text
    assert bob.post(f"{episode}/names", data={"names": "Eve"}).status_code == 404
    assert ann.post(f"{episode}/names", data={"names": "42"}).status_code == 422

    job = ann.scan(episode, sample_video)
    ann.post(f"{episode}/names", data={"names": "Late Arrival"})  # after the scan is fine too
    html = ann.get(f"/jobs/{job}/report").text
    assert all(name in html for name in ("Pat Presenter", "Angela Smith", "Late Arrival"))
    report = Report.model_validate(ann.get(f"/api/jobs/{job}/report").json())
    person = next(f for f in report.findings if f.label.startswith("Unidentified person")
                  and not any(x.rule_id.startswith(("CHD", "HSE")) for x in f.flags))
    offered = {r.full_name: r.release_id for r in _projects(tmp_path).releases_for(
        project.rsplit("/", 1)[1], episode.rsplit("/", 1)[1])}
    body = {"finding_ids": [person.finding_id], "release_id": offered["Late Arrival"],
            "reviewer": {"name": "x y", "initials": "AN"}}
    state = ann.post(f"/api/jobs/{job}/review/names", json=body)
    assert state.status_code == 200 and state.json()["decisions"][person.finding_id]["reviewer"] == "Ann"
    assert bob.post(f"/api/jobs/{job}/review/names", json=body).status_code == 404
    assert ann.post(f"/api/jobs/{job}/review/names", json={**body, "release_id": "made-up"}).status_code == 404
    off = ann.post(f"/api/jobs/{job}/review/unname", json={
        "finding_id": person.finding_id, "reviewer": body["reviewer"]})
    assert off.status_code == 200 and person.finding_id not in off.json()["decisions"]


def test_a_typed_name_gives_way_to_a_form_and_can_be_removed(tmp_path) -> None:
    site = Site(tmp_path)
    ann = site.person("Ann", "Acme")
    project = ann.project()
    ann.post(f"{project}/names", data={"names": "Jane Smith\nSam Green"})
    ann.post(f"{project}/forms", files=_forms(("r.csv", b"full_name,age\nJane Smith,34\n")))
    ids = {r.full_name: r for r in _projects(tmp_path).releases_for(project.rsplit("/", 1)[1], "none")}
    assert set(ids) == {"Jane Smith", "Sam Green"} and ids["Jane Smith"].age == 34
    names = next(f for f in _projects(tmp_path).files(project.rsplit("/", 1)[1], None) if f.suffix == ".names")
    page = ann.get(f"/forms/{names.file_id}").text
    assert "People with a signed release" in page and "Sam Green" in page
    assert ann.get(f"/forms/{names.file_id}/file").status_code == 404
    for record in names.records:
        ann.post(f"/forms/{names.file_id}/names/{record.release_id}/delete")
    assert ann.get(f"/forms/{names.file_id}").status_code == 404
