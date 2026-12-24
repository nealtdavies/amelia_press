"""Reviewer merges: two people findings that are one person (merging.py, review.py)."""

from pathlib import Path

import pytest

from release_me.merging import apply_merges, combine, union_ranges
from release_me.models import (
    Box,
    ClearanceStatus,
    Evidence,
    Finding,
    FindingType,
    MediaInfo,
    ReleaseMatch,
    Report,
    RuleFlag,
    Severity,
    TimeRange,
)
from release_me.review import Category, Decision, ReviewError, Reviewer, ReviewStore, bucket_of, Bucket
from release_me.storage import JobStore

ALEX = Reviewer(name="Alex Reviewer", initials="ar")


def _person(fid, clearance=ClearanceStatus.NEEDS_REVIEW, start=0.0, end=2.0, flags=(), release=None,
            boxes=()) -> Finding:
    return Finding(
        finding_id=fid, finding_type=FindingType.PERSON, label=f"Person {fid}", confidence=0.9,
        clearance=clearance, appearances=[TimeRange(start_s=start, end_s=end)],
        flags=[RuleFlag(rule_id=r, severity=s, message=f"{r} message") for r, s in flags],
        release_match=release, boxes=list(boxes),
    )


def _match(release_id: str) -> ReleaseMatch:
    return ReleaseMatch(release_id=release_id, full_name="A Name", confidence=0.9, evidence=[])


def _logo(fid) -> Finding:
    return Finding(finding_id=fid, finding_type=FindingType.LOGO, label="Logo", confidence=0.9,
                   clearance=ClearanceStatus.NEEDS_REVIEW, appearances=[TimeRange(start_s=0, end_s=1)])


def _setup(tmp_path: Path, findings: list[Finding]) -> tuple[ReviewStore, Report]:
    jobs = JobStore(tmp_path)
    report = Report(job_id="j1", title="T", provider_set="mock", findings=findings,
                    media=MediaInfo(duration_s=60, fps=25, has_audio=True))
    jobs.job_dir("j1").mkdir(parents=True)
    jobs.save_report(report)
    return ReviewStore(jobs), report


def test_time_ranges_are_joined_when_they_overlap_or_touch() -> None:
    joined = union_ranges([TimeRange(start_s=5, end_s=7), TimeRange(start_s=0, end_s=2),
                           TimeRange(start_s=2, end_s=3), TimeRange(start_s=6, end_s=9)])
    assert [(r.start_s, r.end_s) for r in joined] == [(0, 3), (5, 9)]


def test_a_merged_person_can_only_get_stricter() -> None:
    cleared = _person("a", ClearanceStatus.LIKELY_CLEARED)
    uncleared = _person("b", ClearanceStatus.UNCLEARED)
    assert combine(cleared, uncleared).clearance is ClearanceStatus.UNCLEARED
    assert combine(uncleared, cleared).clearance is ClearanceStatus.UNCLEARED
    assert combine(cleared, _person("c", ClearanceStatus.NOT_REQUIRED)).clearance is ClearanceStatus.LIKELY_CLEARED


def test_every_flag_and_the_boxes_and_times_are_kept() -> None:
    keep = _person("a", start=0, end=2, flags=[("HSE-02", Severity.INFO)], boxes=[Box(t_s=1, x=.1, y=.1, w=.1, h=.1)])
    other = _person("b", start=10, end=12, flags=[("HSE-01", Severity.HIGH), ("HSE-02", Severity.INFO)],
                    boxes=[Box(t_s=0.5, x=.2, y=.2, w=.1, h=.1)])
    merged = combine(keep, other)
    assert [f.rule_id for f in merged.flags] == ["HSE-02", "HSE-01"]  # nothing lost, none repeated
    assert [(r.start_s, r.end_s) for r in merged.appearances] == [(0, 2), (10, 12)]
    assert [b.t_s for b in merged.boxes] == [0.5, 1]
    assert merged.attributes["merged_from"] == "b"
    assert merged.finding_id == "a"


def test_two_different_release_forms_force_a_review() -> None:
    a = _person("a", ClearanceStatus.LIKELY_CLEARED, release=_match("R1"))
    b = _person("b", ClearanceStatus.LIKELY_CLEARED, release=_match("R2"))
    merged = combine(a, b)
    assert merged.clearance is ClearanceStatus.NEEDS_REVIEW
    assert merged.release_match.release_id == "R1"
    assert [m.release_id for m in merged.alternative_matches] == ["R2"]


def test_a_release_on_either_side_is_kept() -> None:
    merged = combine(_person("a"), _person("b", release=_match("R2")))
    assert merged.release_match.release_id == "R2"


def test_evidence_is_not_repeated() -> None:
    e = Evidence(kind="face_similarity", detail="same")
    keep = _person("a").model_copy(update={"evidence": [e]})
    other = _person("b").model_copy(update={"evidence": [e, Evidence(kind="x", detail="y")]})
    assert len(combine(keep, other).evidence) == 2


def test_no_merges_returns_the_same_report() -> None:
    report = Report(job_id="j", title="T", provider_set="m", findings=[_person("a")],
                    media=MediaInfo(duration_s=1, fps=25, has_audio=False))
    assert apply_merges(report, {}) is report


def test_a_merge_pointing_at_a_missing_finding_is_ignored() -> None:
    report = Report(job_id="j", title="T", provider_set="m", findings=[_person("a")],
                    media=MediaInfo(duration_s=1, fps=25, has_audio=False))
    assert [f.finding_id for f in apply_merges(report, {"gone": "a", "a": "nowhere"}).findings] == ["a"]


def test_merge_through_the_store_records_audit_and_resets_decisions(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_person("a"), _person("b"), _person("c")])
    store.decide(report, "a", Decision.ACTION_REQUIRED, "wrong", ALEX)
    review = store.merge(report, "a", "b", "same man, hat on in the second", ALEX)
    assert review.merges == {"b": "a"}
    assert "a" not in review.decisions  # a new person needs a fresh decision
    eff = store.effective(report)
    assert [f.finding_id for f in eff.findings] == ["a", "c"]
    assert review.audit[-1].action == "merge" and "same man" in review.audit[-1].detail
    # the report on disk is untouched
    assert [f.finding_id for f in store._jobs.load_report("j1").findings] == ["a", "b", "c"]


def test_counts_and_sign_off_use_the_merged_view(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_person("a", ClearanceStatus.LIKELY_CLEARED),
                                      _person("b", ClearanceStatus.LIKELY_CLEARED)])
    assert store.overview(report).total == 2
    store.merge(report, "a", "b", "same", ALEX)
    assert store.overview(report).total == 1
    store.sign_off(report, Category.PEOPLE, ALEX, confirm=True)
    assert store.load("j1").signoffs[Category.PEOPLE].findings_total == 1


def test_a_merge_cannot_loosen_a_child_flag(tmp_path: Path) -> None:
    child = _person("a", ClearanceStatus.UNCLEARED, flags=[("HSE-01", Severity.HIGH)])
    adult = _person("b", ClearanceStatus.LIKELY_CLEARED)
    store, report = _setup(tmp_path, [adult, child])
    store.merge(report, "b", "a", "same person", ALEX)
    merged = store.effective(report).findings[0]
    assert merged.finding_id == "b"
    assert merged.clearance is ClearanceStatus.UNCLEARED
    assert store.state(report).categories["b"] is Category.CHILDREN  # moves to the children list
    assert bucket_of(merged, store.load("j1")) is Bucket.NEEDS_REVIEW
    with pytest.raises(ReviewError):  # still has to be decided before anyone can sign
        store.sign_off(report, Category.CHILDREN, ALEX, confirm=True)


@pytest.mark.parametrize(("keep", "absorb", "why"), [
    ("a", "a", "different"),
    ("a", "missing", "does not exist"),
    ("a", "logo", "Only people"),
])
def test_bad_merges_are_refused(tmp_path: Path, keep: str, absorb: str, why: str) -> None:
    store, report = _setup(tmp_path, [_person("a"), _logo("logo")])
    with pytest.raises(ReviewError, match=why):
        store.merge(report, keep, absorb, "reason", ALEX)


def test_a_reason_is_required(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_person("a"), _person("b")])
    with pytest.raises(ReviewError, match="reason") as caught:
        store.merge(report, "a", "b", "   ", ALEX)
    assert caught.value.status == 422


def test_merging_is_blocked_once_the_category_is_signed(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_person("a", ClearanceStatus.LIKELY_CLEARED),
                                      _person("b", ClearanceStatus.LIKELY_CLEARED)])
    store.sign_off(report, Category.PEOPLE, ALEX, confirm=True)
    with pytest.raises(ReviewError, match="signed off"):
        store.merge(report, "a", "b", "same", ALEX)
    store.reopen(report, Category.PEOPLE, "need to fix", ALEX)
    store.merge(report, "a", "b", "same", ALEX)  # allowed again


def test_a_signed_children_list_cannot_be_changed_by_merging_into_it(tmp_path: Path) -> None:
    child = _person("a", ClearanceStatus.LIKELY_CLEARED, flags=[("HSE-01", Severity.INFO)])
    store, report = _setup(tmp_path, [_person("b", ClearanceStatus.LIKELY_CLEARED), child])
    store.sign_off(report, Category.CHILDREN, ALEX, confirm=True)
    with pytest.raises(ReviewError, match="Children is signed off"):
        store.merge(report, "b", "a", "same person", ALEX)  # b is unsigned, a's list is signed
    assert store.load("j1").merges == {}


def test_chains_stay_flat(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_person("a"), _person("b"), _person("c")])
    store.merge(report, "b", "c", "same", ALEX)       # c into b
    review = store.merge(report, "a", "b", "same", ALEX)  # b (with c) into a
    assert review.merges == {"b": "a", "c": "a"}
    eff = store.effective(report)
    assert [f.finding_id for f in eff.findings] == ["a"]
    assert eff.findings[0].attributes["merged_from"] == "b, c"


def test_unmerge_restores_both_and_clears_their_decisions(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_person("a"), _person("b")])
    store.merge(report, "a", "b", "same", ALEX)
    store.decide(report, "a", Decision.ACTION_REQUIRED, "pending", ALEX)
    review = store.unmerge(report, "b", "I was wrong, different men", ALEX)
    assert review.merges == {} and review.decisions == {}
    assert [f.finding_id for f in store.effective(report).findings] == ["a", "b"]
    assert review.audit[-1].action == "unmerge"


def test_unmerge_needs_a_merge_and_a_reason(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_person("a"), _person("b")])
    with pytest.raises(ReviewError, match="not merged"):
        store.unmerge(report, "b", "reason", ALEX)
    store.merge(report, "a", "b", "same", ALEX)
    with pytest.raises(ReviewError, match="reason"):
        store.unmerge(report, "b", "", ALEX)


def test_unmerge_is_blocked_while_the_category_is_signed(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_person("a", ClearanceStatus.LIKELY_CLEARED),
                                      _person("b", ClearanceStatus.LIKELY_CLEARED)])
    store.merge(report, "a", "b", "same", ALEX)
    store.sign_off(report, Category.PEOPLE, ALEX, confirm=True)
    with pytest.raises(ReviewError, match="signed off"):
        store.unmerge(report, "b", "reason", ALEX)


def test_an_old_review_file_without_merges_still_loads(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_person("a")])
    path = store._path("j1")
    path.write_text('{"job_id": "j1", "decisions": {}, "signoffs": {}, "audit": []}', "utf-8")
    assert store.load("j1").merges == {}
