"""The key points at the top of a report (summary.py), and grouped rows on the blur list."""

from datetime import UTC, datetime

from release_me.models import (Box, ClearanceStatus, Finding, FindingType, MediaInfo, Report, RuleFlag, Severity,
                               TimeRange)
from release_me.pdf import render_pdf_html
from release_me.redaction import build_redaction_list
from release_me.report import render_html
from release_me.review import static_state
from release_me.summary import key_points, split_notices, visits


def _flag(rule: str, severity: Severity) -> RuleFlag:
    return RuleFlag(rule_id=rule, severity=severity, message="m")


def _finding(fid: str, kind: FindingType, label: str, clearance=ClearanceStatus.NEEDS_REVIEW, flags=(), boxes=(),
             **attributes: str) -> Finding:
    return Finding(finding_id=fid, finding_type=kind, label=label, confidence=0.5, clearance=clearance,
                   appearances=[TimeRange(start_s=1, end_s=3)], flags=list(flags), boxes=list(boxes),
                   attributes=attributes)


def _report(*findings: Finding) -> Report:
    media = MediaInfo(duration_s=60, width=1280, height=720, fps=25.0, has_audio=True)
    return Report(job_id="j", title="T", media=media, provider_set="google", findings=list(findings),
                  generated_at=datetime(2026, 1, 1, tzinfo=UTC))


def test_key_points_put_children_first_and_count_what_a_group_gathers() -> None:
    points = key_points(_report(
        _finding("L1", FindingType.LOGO, "Samsung", flags=[_flag("HSE-06", Severity.WARN)]),
        _finding("L2", FindingType.LOGO, "Lanvin", flags=[_flag("BRD-03", Severity.WARN)]),
        _finding("L3", FindingType.LOGO, "BBC", ClearanceStatus.NOT_REQUIRED, own_brand="yes"),
        _finding("L5", FindingType.LOGO, "Vinnies", flags=[_flag("BRD-06", Severity.WARN)], brand_kind="sign"),
        _finding("L6", FindingType.LOGO, "Trade mark: Mickey Mouse (Disney)", flags=[_flag("HSE-07", Severity.WARN)],
                 brand_kind="trademark"),
        _finding("L4", FindingType.LOGO, "Unclear logos to identify (3)", grouped="3"),
        _finding("P1", FindingType.PERSON, "Person 1", ClearanceStatus.UNCLEARED),
        _finding("P2", FindingType.PERSON, "Person 2", ClearanceStatus.UNCLEARED, [_flag("HSE-01", Severity.HIGH)]),
        _finding("P3", FindingType.PERSON, "Faces seen briefly (9)", flags=[_flag("HSE-04", Severity.WARN)],
                 grouped="9"),
        _finding("A1", FindingType.ARTWORK, "Background pictures (12)", grouped="12")))
    assert points[0].text.startswith("1 person may be under 18")
    text = " | ".join(p.text for p in points)
    assert "1 other person on screen has no signed release" in text
    assert "9 other glimpses of faces too brief or unclear to identify" in text
    assert "1 well-known brand may be too prominent: Lanvin." in text
    assert "1 other well-known brand to cover or clear: Samsung." in text
    assert "1 trade mark image to cover or clear: Mickey Mouse (Disney)." in text
    assert "1 name on screen in more than one shot, possible undue prominence: Vinnies." in text
    assert "3 badges or logos the scan could not name" in text and "12 small pictures in the background" in text
    assert "BBC" not in text  # the channel's own brand is settled
    assert [p.severity for p in points] == sorted((p.severity for p in points),
                                                  key=[Severity.HIGH, Severity.WARN, Severity.INFO].index)


def test_looking_young_and_looking_twenty_something_are_counted_apart() -> None:
    points = key_points(_report(
        _finding("P1", FindingType.PERSON, "Person 1", ClearanceStatus.UNCLEARED, [_flag("HSE-04", Severity.WARN)]),
        _finding("P2", FindingType.PERSON, "Person 2", ClearanceStatus.UNCLEARED, [_flag("HSE-04", Severity.INFO)]),
        _finding("P3", FindingType.PERSON, "Person 3", ClearanceStatus.UNCLEARED, [_flag("HSE-04", Severity.INFO)])))
    assert [(p.severity, p.finding_ids) for p in points] == [
        (Severity.HIGH, ["P1", "P2", "P3"]), (Severity.WARN, ["P1"]), (Severity.INFO, ["P2", "P3"])]


def test_fact_points_speak_of_trusted_and_independent_sources() -> None:
    points = key_points(_report(
        _finding("F1", FindingType.FACT, "A.", verification="disputed"),
        _finding("F2", FindingType.FACT, "B.", verification="partially_verified")))
    assert [p.text for p in points] == ["1 fact contradicted by a trusted source.",
                                        "1 fact of 2 could not be confirmed by three independent sources."]


def test_a_clean_programme_has_no_key_points() -> None:
    assert key_points(_report()) == []


def test_gaps_in_the_scan_are_kept_apart_from_notes_on_method() -> None:
    gaps, notes = split_notices(["Music was NOT identified: no service.", "The rest were not analysed for these.",
                                 "Flags were found but are not treated as branding: Union Jack."])
    assert len(gaps) == 2 and len(notes) == 1


def test_two_faces_in_one_group_get_a_blur_row_each() -> None:
    left, right = Box(t_s=2, x=0.0, y=0.1, w=0.1, h=0.1), Box(t_s=2, x=0.8, y=0.1, w=0.1, h=0.1)
    grouped = _finding("P1", FindingType.PERSON, "Faces", boxes=[left, right], grouped="2")
    alone = _finding("P2", FindingType.PERSON, "One", boxes=[left, right])
    rows = build_redaction_list(_report(grouped, alone)).rows
    assert sorted(r.box.w for r in rows if r.finding_id == "P1") == [0.1, 0.1]
    assert [round(r.box.w, 2) for r in rows if r.finding_id == "P2"] == [0.9]


def test_short_gaps_are_joined_for_reading_but_long_ones_are_not() -> None:
    finding = _finding("P1", FindingType.PERSON, "One").model_copy(update={"appearances": [
        TimeRange(start_s=s, end_s=e) for s, e in ((0, 2), (4, 5), (30, 31))]})
    assert [(v.start_s, v.end_s) for v in visits(finding)] == [(0, 5), (30, 31)]
    assert len(build_redaction_list(_report(finding)).rows) == 3  # the blur list keeps them apart


def test_the_page_and_the_pdf_lead_with_key_points_and_fold_method_notes_away() -> None:
    report = _report(_finding("P1", FindingType.PERSON, "One", ClearanceStatus.UNCLEARED,
                              [_flag("HSE-04", Severity.WARN)]),
                     _finding("L1", FindingType.LOGO, "Unclear logos to identify (2)", grouped="2"))
    report.notices = ["Music was NOT identified: no service.", "Flags are not treated as branding."]
    page = render_html(report)
    assert page.index("Not covered by this scan") < page.index("Music was NOT identified")
    assert page.index("1 note</span>") < page.index("Flags are not treated as branding.")
    pdf = render_pdf_html(report, static_state(report), datetime(2026, 1, 1, tzinfo=UTC))
    assert pdf.index("Key points") < pdf.index("1 person on screen has no signed release") < pdf.index("Summary")
    assert pdf.index("Limits of this report") < pdf.index("Flags are not treated as branding.")
    assert "Uncleared, 0%" not in pdf  # a face has no confidence of its own


def test_places_are_suggestions_in_the_key_points() -> None:
    [point] = key_points(_report(_finding("G1", FindingType.LOCATION, "Possibly Marazion Beach (55%)"),
                                 _finding("G2", FindingType.LOCATION, "Possibly Big Ben (91%)")))
    assert point.text == "2 places suggested, to be confirmed: Marazion Beach (55%), Big Ben (91%)."
