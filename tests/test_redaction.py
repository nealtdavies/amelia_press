"""Blur list (redaction.py): selection, timecode, position union and CSV safety."""

import csv
import io

import pytest

from release_me.models import (
    Box,
    ClearanceStatus,
    Finding,
    FindingType,
    MediaInfo,
    Report,
    RuleFlag,
    Severity,
    TimeRange,
)
from release_me.redaction import CSV_COLUMNS, build_redaction_list, timecode, to_csv


def _finding(fid, ftype, clearance, flags=(), spans=((0.0, 4.0),), boxes=(), label="Item"):
    return Finding(
        finding_id=fid, finding_type=ftype, label=label, confidence=0.9, clearance=clearance,
        appearances=[TimeRange(start_s=a, end_s=b) for a, b in spans],
        flags=[RuleFlag(rule_id=r, severity=s, message="m") for r, s in flags],
        boxes=list(boxes),
    )


def _report(findings, fps=25.0) -> Report:
    return Report(job_id="j1", title="T", provider_set="mock", findings=findings,
                  media=MediaInfo(duration_s=60, fps=fps, has_audio=True))


@pytest.mark.parametrize(("seconds", "fps", "expected"), [
    (0.0, 25, "00:00:00:00"),
    (1.0, 25, "00:00:01:00"),
    (1.04, 25, "00:00:01:01"),          # one frame at 25 fps = 40 ms
    (3661.96, 25, "01:01:01:24"),       # last frame of the second
    (3600.0, 50, "01:00:00:00"),
    (1.0, 29.97, None),                 # drop-frame not supported
    (1.0, None, None),
])
def test_timecode(seconds, fps, expected) -> None:
    assert timecode(seconds, fps) == expected


def test_timecode_matches_smpte_frame_count_formula() -> None:
    # SMPTE EG 40 (25 fps): frame_count = HH*90000 + MM*1500 + SS*25 + FF
    tc = timecode(123456 / 25, 25)
    hh, mm, ss, ff = (int(p) for p in tc.split(":"))
    assert hh * 90000 + mm * 1500 + ss * 25 + ff == 123456


def test_selection_rules() -> None:
    findings = [
        _finding("P1", FindingType.PERSON, ClearanceStatus.LIKELY_CLEARED),  # cleared adult
        _finding("P2", FindingType.PERSON, ClearanceStatus.UNCLEARED),
        _finding("P3", FindingType.PERSON, ClearanceStatus.NEEDS_REVIEW,
                 flags=[("CHD-01", Severity.HIGH)]),
        _finding("L1", FindingType.LOGO, ClearanceStatus.NEEDS_REVIEW,
                 flags=[("BRD-01", Severity.INFO)]),                        # info only
        _finding("L2", FindingType.LOGO, ClearanceStatus.NEEDS_REVIEW,
                 flags=[("BRD-02", Severity.WARN)]),
        _finding("M1", FindingType.MUSIC, ClearanceStatus.UNCLEARED,
                 flags=[("BRD-01", Severity.WARN)]),                        # cannot blur
        _finding("X1", FindingType.LOCATION, ClearanceStatus.NEEDS_REVIEW),
    ]
    ids = [r.finding_id for r in build_redaction_list(_report(findings)).rows]
    assert sorted(ids) == ["L2", "P2", "P3"]


def test_one_row_per_appearance_with_union_box() -> None:
    boxes = [
        Box(t_s=0.0, x=0.1, y=0.2, w=0.2, h=0.2),
        Box(t_s=2.0, x=0.2, y=0.1, w=0.2, h=0.2),
        Box(t_s=30.0, x=0.5, y=0.5, w=0.1, h=0.1),
    ]
    f = _finding("P1", FindingType.PERSON, ClearanceStatus.UNCLEARED,
                 spans=((0.0, 2.0), (30.0, 30.0), (50.0, 51.0)), boxes=boxes)
    rows = build_redaction_list(_report([f])).rows
    assert [(r.start_s, r.end_s) for r in rows] == [(0.0, 2.0), (30.0, 30.0), (50.0, 51.0)]
    first = rows[0].box
    assert (first.x, first.y, first.w, first.h) == (0.1, 0.1, pytest.approx(0.3), 0.3)
    assert rows[1].box.x == 0.5
    assert rows[2].box is None  # no sampled position inside this appearance
    assert rows[0].start_tc == "00:00:00:00" and rows[0].end_tc == "00:00:02:00"


def test_csv_quotes_everything_and_neutralises_formulas() -> None:
    f = _finding("P1", FindingType.PERSON, ClearanceStatus.UNCLEARED,
                 label='=HYPERLINK("http://x","y")', flags=[("CHD-01", Severity.HIGH)])
    text = to_csv(build_redaction_list(_report([f])))
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0] == CSV_COLUMNS
    assert rows[1][2] == "'=HYPERLINK(\"http://x\",\"y\")"
    assert rows[1][4] == "CHD-01"
    assert rows[1][-1] == "unknown - check whole frame"
    assert all(line.startswith('"') for line in text.strip().split("\r\n"))
