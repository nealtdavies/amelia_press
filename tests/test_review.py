"""Reviewer decisions, category sign-off and the audit trail (review.py)."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from release_me.models import (
    ClearanceStatus,
    Finding,
    FindingType,
    MediaInfo,
    Report,
    RuleFlag,
    Severity,
    TimeRange,
)
from release_me.review import (
    Category,
    Decision,
    ReviewError,
    Reviewer,
    ReviewStore,
    bucket_of,
    category_of,
)
from release_me.storage import JobStore

ALEX = Reviewer(name="Alex Reviewer", initials="ar")


def _finding(fid, ftype=FindingType.PERSON, clearance=ClearanceStatus.NEEDS_REVIEW, flags=()):
    return Finding(
        finding_id=fid, finding_type=ftype, label=f"Item {fid}", confidence=0.9,
        clearance=clearance, appearances=[TimeRange(start_s=1.0, end_s=2.0)],
        flags=[RuleFlag(rule_id=r, severity=s, message="m") for r, s in flags],
    )


def _setup(tmp_path: Path, findings: list[Finding]) -> tuple[ReviewStore, Report]:
    jobs = JobStore(tmp_path)
    report = Report(job_id="j1", title="T", provider_set="mock", findings=findings,
                    media=MediaInfo(duration_s=60, fps=25, has_audio=True))
    jobs.job_dir("j1").mkdir(parents=True)
    jobs.save_report(report)
    return ReviewStore(jobs), report


@pytest.mark.parametrize(("ftype", "flags", "expected"), [
    (FindingType.LOGO, (), Category.LOGOS),
    (FindingType.ARTWORK, (), Category.ARTWORK),
    (FindingType.MUSIC, (), Category.AUDIO),
    (FindingType.LOCATION, (), Category.PLACES),
    (FindingType.FACT, (), Category.FACTS),
    (FindingType.PERSON, (), Category.PEOPLE),
    (FindingType.PERSON, (("CHD-08", Severity.INFO),), Category.PEOPLE),  # info flag only
    (FindingType.PERSON, (("HSE-01", Severity.HIGH),), Category.CHILDREN),
    (FindingType.PERSON, (("CHD-01", Severity.HIGH),), Category.CHILDREN),
])
def test_every_finding_lands_in_exactly_one_category(ftype, flags, expected) -> None:
    assert category_of(_finding("F1", ftype, flags=flags)) is expected


def test_buckets_follow_scan_rating_until_reviewer_decides(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_finding("F1", clearance=ClearanceStatus.UNCLEARED)])
    finding = report.findings[0]
    assert bucket_of(finding, store.load("j1")).value == "needs_review"
    store.decide(report, "F1", Decision.ACTION_REQUIRED, "Chase the form.", ALEX)  # only a person says so
    assert bucket_of(finding, store.load("j1")).value == "action_required"
    store.decide(report, "F1", Decision.CLEARED, "Release found in paperwork.", ALEX)
    assert bucket_of(finding, store.load("j1")).value == "cleared"


def test_overriding_the_scan_needs_a_note(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_finding("F1", clearance=ClearanceStatus.NEEDS_REVIEW)])
    with pytest.raises(ReviewError, match="note is required"):
        store.decide(report, "F1", Decision.CLEARED, "   ", ALEX)
    with pytest.raises(ReviewError, match="note is required"):
        store.decide(report, "F1", Decision.ACTION_REQUIRED, "", ALEX)


def test_clearing_a_high_flag_finding_needs_a_note_even_if_scan_cleared_it(tmp_path: Path) -> None:
    f = _finding("F1", clearance=ClearanceStatus.LIKELY_CLEARED, flags=(("BRD-01", Severity.HIGH),))
    store, report = _setup(tmp_path, [f])
    with pytest.raises(ReviewError, match="note is required"):
        store.decide(report, "F1", Decision.CLEARED, "", ALEX)


def test_scan_cleared_finding_needs_no_note(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_finding("F1", clearance=ClearanceStatus.LIKELY_CLEARED)])
    store.decide(report, "F1", Decision.CLEARED, "", ALEX)


def test_unknown_finding_is_refused(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_finding("F1")])
    with pytest.raises(ReviewError, match="does not exist"):
        store.decide(report, "F9", Decision.CLEARED, "x", ALEX)


def test_sign_off_blocked_while_anything_unresolved(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_finding("F1", FindingType.LOGO),
                                      _finding("F2", FindingType.LOGO,
                                               ClearanceStatus.LIKELY_CLEARED)])
    with pytest.raises(ReviewError, match="1 finding"):
        store.sign_off(report, Category.LOGOS, ALEX, confirm=True)
    store.decide(report, "F1", Decision.ACTION_REQUIRED, "Ask the brand owner.", ALEX)
    with pytest.raises(ReviewError, match="1 finding"):  # action required is still unresolved
        store.sign_off(report, Category.LOGOS, ALEX, confirm=True)
    store.decide(report, "F1", Decision.CLEARED, "Brand owner replied, cleared.", ALEX)
    review = store.sign_off(report, Category.LOGOS, ALEX, confirm=True)
    signed = review.signoffs[Category.LOGOS]
    assert (signed.findings_total, signed.cleared_by_reviewer, signed.cleared_by_scan) == (2, 1, 1)
    assert signed.initials == "AR" and signed.reviewer == "Alex Reviewer"


def test_sign_off_needs_explicit_confirmation(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [])
    with pytest.raises(ReviewError, match="confirmation"):
        store.sign_off(report, Category.LOGOS, ALEX, confirm=False)


def test_empty_category_can_be_signed_and_every_category_signed_completes_the_review(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [])
    assert not store.overview(report).complete
    for category in Category:
        store.sign_off(report, category, ALEX, confirm=True)
    overview = store.overview(report)
    assert overview.complete and overview.total == 0
    with pytest.raises(ReviewError, match="already signed"):
        store.sign_off(report, Category.LOGOS, ALEX, confirm=True)


def test_signed_category_is_locked_until_reopened_with_a_reason(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_finding("F1", FindingType.LOGO,
                                               ClearanceStatus.LIKELY_CLEARED)])
    store.sign_off(report, Category.LOGOS, ALEX, confirm=True)
    with pytest.raises(ReviewError, match="signed off"):
        store.decide(report, "F1", Decision.ACTION_REQUIRED, "changed my mind", ALEX)
    with pytest.raises(ReviewError, match="reason"):
        store.reopen(report, Category.LOGOS, " ", ALEX)
    store.reopen(report, Category.LOGOS, "New information.", ALEX)
    store.decide(report, "F1", Decision.ACTION_REQUIRED, "changed my mind", ALEX)
    with pytest.raises(ReviewError, match="not signed off"):
        store.reopen(report, Category.PEOPLE, "x", ALEX)


def test_audit_trail_records_every_change_in_order(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_finding("F1", FindingType.LOGO)])
    store.decide(report, "F1", Decision.CLEARED, "Fine.", ALEX)
    store.sign_off(report, Category.LOGOS, ALEX, confirm=True)
    store.reopen(report, Category.LOGOS, "Recheck.", ALEX)
    assert [(e.action, e.target) for e in store.load("j1").audit] == [
        ("decision", "F1"), ("signoff", "logos"), ("reopen", "logos")]


def test_review_survives_reload_from_disk(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_finding("F1", FindingType.LOGO)])
    store.decide(report, "F1", Decision.CLEARED, "Fine.", ALEX)
    again = ReviewStore(JobStore(tmp_path)).load("j1")
    assert again.decisions["F1"].note == "Fine." and not list(tmp_path.rglob("*.tmp"))


def test_sign_off_goes_stale_if_the_report_changes(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_finding("F1", FindingType.LOGO,
                                               ClearanceStatus.LIKELY_CLEARED)])
    store.sign_off(report, Category.LOGOS, ALEX, confirm=True)
    logos = list(Category).index(Category.LOGOS)
    assert not store.overview(report).categories[logos].signoff_stale
    report.title = "Re-run"
    store._jobs.save_report(report)  # analysis re-run: different bytes, different digest
    row = store.overview(report).categories[logos]
    assert row.signoff_stale and not store.overview(report).complete


def test_overview_counts_add_up(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [
        _finding("F1", clearance=ClearanceStatus.UNCLEARED),
        _finding("F2", clearance=ClearanceStatus.NEEDS_REVIEW),
        _finding("F3", clearance=ClearanceStatus.LIKELY_CLEARED),
        _finding("F4", FindingType.MUSIC, ClearanceStatus.NOT_REQUIRED),
    ])
    o = store.overview(report)
    assert (o.total, o.action_required, o.needs_review, o.cleared) == (4, 0, 2, 2)
    assert sum(r.total for r in o.categories) == o.total
    assert [r.category for r in o.categories] == list(Category)


@pytest.mark.parametrize(("name", "initials"), [
    ("A", "AR"), ("", "AR"), ("Alex Reviewer", "A"), ("Alex Reviewer", "ABCDEF"),
    ("Alex Reviewer", "A1"), ("Alex\nReviewer", "AR"),
])
def test_reviewer_identity_is_validated(name: str, initials: str) -> None:
    with pytest.raises(ValidationError):
        Reviewer(name=name, initials=initials)


def test_reviewer_is_normalised() -> None:
    r = Reviewer(name="  Alex   Reviewer ", initials=" ar ")
    assert (r.name, r.initials) == ("Alex Reviewer", "AR")


def test_state_exposes_server_side_categories_buckets_and_note_rules(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [
        _finding("F1", clearance=ClearanceStatus.UNCLEARED, flags=(("HSE-01", Severity.HIGH),)),
        _finding("F2", FindingType.LOGO, ClearanceStatus.LIKELY_CLEARED),
        _finding("F3", FindingType.MUSIC, ClearanceStatus.LIKELY_CLEARED,
                 flags=(("BRD-01", Severity.HIGH),)),
    ])
    state = store.state(report)
    assert state.categories == {"F1": Category.CHILDREN, "F2": Category.LOGOS, "F3": Category.AUDIO}
    assert {k: v.value for k, v in state.buckets.items()} == {
        "F1": "needs_review", "F2": "cleared", "F3": "cleared"}
    assert state.clear_needs_note == ["F1", "F3"]  # F2 is scan-cleared with no high flag
