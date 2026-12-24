"""The three levels: what each lists, what is always listed, and that nothing is left out silently."""

import pytest

from release_me.compliance import flag
from release_me.listing import Level, ScanLevels, apply_levels, is_listed
from release_me.models import (ClearanceStatus, Finding, FindingType, MediaInfo, ReleaseMatch, Report, Severity,
                               TimeRange, utcnow)
from release_me.pdf import render_pdf_html
from release_me.review import Category, Reviewer, ReviewStore
from release_me.series import build_series_report
from release_me.storage import JobStore

HOUR = 3600.0
ORDER = [Level.EVERYTHING, Level.STANDARD, Level.PROMINENT]


def _finding(kind: FindingType, *flags, fid: str = "X1", seconds: float = 2.0, **attributes: str) -> Finding:
    return Finding(finding_id=fid, finding_type=kind, label=fid, confidence=0.5, clearance=ClearanceStatus.NOT_REQUIRED,
                   appearances=[TimeRange(start_s=0, end_s=seconds)], attributes=attributes, flags=list(flags))


def _warn(rule: str, severity: Severity = Severity.WARN):
    return flag(rule, severity, "x")


CASES = [
    (_finding(FindingType.LOGO, _warn("BRD-02"), shots="1"), 3),  # a close-up of a big brand
    (_finding(FindingType.LOGO, _warn("BRD-03"), brand_kind="sign", shots="4"), 3),
    (_finding(FindingType.LOGO, _warn("HSE-06"), shots="1"), 2),  # a big brand, once and small
    (_finding(FindingType.LOGO, _warn("HSE-08"), brand_kind="unidentified"), 2),
    (_finding(FindingType.LOGO, brand_kind="sign", shots="2"), 2),
    (_finding(FindingType.LOGO, _warn("BRD-02"), brand_kind="sign", shots="1"), 1),  # one shot of a shop front
    (_finding(FindingType.PERSON, seconds=90), 3),
    (_finding(FindingType.PERSON, seconds=5), 2),
    (_finding(FindingType.PERSON, _warn("HSE-02", Severity.INFO)), 1),  # an adult passing by
    (_finding(FindingType.LOCATION, corroboration="speech at 0:01"), 3),
    (_finding(FindingType.LOCATION, corroboration="none: Google's match alone"), 2),
    (_finding(FindingType.LOCATION, corroboration="none: weak match", weak_match="yes"), 1),
    # Whatever the level:
    (_finding(FindingType.PERSON, _warn("HSE-01", Severity.HIGH)), 3),  # a possible child
    (_finding(FindingType.PERSON, _warn("HSE-04")), 3),  # could be a teenager
    (_finding(FindingType.PERSON, _warn("HSE-04"), grouped="9"), 3),
    (_finding(FindingType.LOGO, _warn("BRD-05", Severity.HIGH), brand_kind="sign", shots="1"), 3),
    (_finding(FindingType.ARTWORK), 3), (_finding(FindingType.MUSIC), 3), (_finding(FindingType.FACT), 3),
]


@pytest.mark.parametrize(("finding", "levels"), CASES)
def test_each_find_is_listed_down_to_its_own_level(finding: Finding, levels: int) -> None:
    listed = [is_listed(finding, ScanLevels(logos=v, people=v, places=v), HOUR) for v in ORDER]
    assert listed == [n < levels for n in range(3)]


def test_someone_with_a_release_is_a_main_person_however_briefly_seen() -> None:
    person = _finding(FindingType.PERSON, seconds=1)
    person.release_match = ReleaseMatch(release_id="R1", full_name="Sam", confidence=0.9, evidence=[])
    assert is_listed(person, ScanLevels(people=Level.PROMINENT), HOUR)


def test_a_main_person_in_a_short_programme_needs_less_time() -> None:
    person = _finding(FindingType.PERSON, seconds=7)
    assert is_listed(person, ScanLevels(people=Level.PROMINENT), 600)
    assert not is_listed(person, ScanLevels(people=Level.PROMINENT), HOUR)


def _report(*findings: Finding) -> Report:
    return Report(job_id="j1", title="T", media=MediaInfo(duration_s=HOUR, has_audio=True), provider_set="test",
                  findings=list(findings))


def test_the_report_says_what_was_left_out_and_keeps_what_was_decided() -> None:
    report = _report(_finding(FindingType.PERSON, fid="P1", seconds=5),
                     _finding(FindingType.PERSON, fid="P2", seconds=5),
                     _finding(FindingType.PERSON, fid="P3", seconds=90),
                     _finding(FindingType.LOCATION, fid="G1", corroboration="none: x"))
    levels = ScanLevels(people=Level.PROMINENT, places=Level.PROMINENT)
    seen = apply_levels(report, levels, decided={"P2"})
    assert [f.finding_id for f in seen.findings] == ["P2", "P3"]
    assert seen.notices[-1].startswith("Not listed, because of this project's scan settings: 1 person, 1 place.")
    assert len(report.findings) == 4 and apply_levels(report, ScanLevels()) is report  # nothing left out, no notice


def test_a_signature_stops_counting_when_the_list_it_covered_changes(tmp_path) -> None:
    jobs = JobStore(tmp_path)
    report = _report(_finding(FindingType.PERSON, fid="P1", seconds=90),
                     _finding(FindingType.PERSON, fid="P2", seconds=5))
    jobs.job_dir("j1").mkdir(parents=True)
    jobs.save_report(report)
    levels = ScanLevels(people=Level.PROMINENT)
    reviews = ReviewStore(jobs, lambda _: levels)
    reviews.sign_off(report, Category.PEOPLE, Reviewer(name="Sam Lee", initials="SL"), confirm=True)
    stale = {c.category: c.signoff_stale for c in reviews.overview(report).categories}
    assert not stale[Category.PEOPLE]
    levels = ScanLevels(people=Level.EVERYTHING)
    people = next(c for c in reviews.overview(report).categories if c.category is Category.PEOPLE)
    assert people.total == 2 and people.signoff_stale


def test_wording_seen_once_does_not_count_towards_the_series_totals() -> None:
    once = _finding(FindingType.LOGO, fid="Way out", brand_kind="sign", shots="1")
    often = _finding(FindingType.LOGO, fid="Vinnies", brand_kind="sign", shots="3")
    assert [b.label for b in build_series_report("S", [_report(once, often)]).brands] == ["Vinnies"]


def test_the_pdf_vouches_for_a_name_only_when_the_signer_was_signed_in(tmp_path) -> None:
    jobs = JobStore(tmp_path)
    report = _report(_finding(FindingType.PERSON, fid="P1", seconds=90))
    jobs.job_dir("j1").mkdir(parents=True)
    jobs.save_report(report)
    reviews = ReviewStore(jobs)
    for user_id, words in [("u1", "that of the signed-in account"), (None, "not an authenticated identity")]:
        signer = Reviewer(name="Sam Lee", initials="SL", user_id=user_id)
        reviews.sign_off(report, Category.PEOPLE, signer, confirm=True)
        assert words in render_pdf_html(report, reviews.state(report), utcnow())
        reviews.reopen(report, Category.PEOPLE, "Another look is needed", Reviewer(name="Sam Lee", initials="SL"))
