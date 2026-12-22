"""Blur list: what an editor may need to obscure, when and where (BRD-12, CHD-*).

Rows are derived from a finished :class:`Report`:

* people who are not likely cleared (unmatched, unsigned, needs review) and
  every possible minor, whatever their release status (BBC s9: 9.2.1, 9.4.6).
  Incidental adults (HSE-02, consent not normally required) are left off;
* logos and artwork carrying a prominence flag at WARN or above (BBC s15:
  15.4.1, 15.4.9, 15.4.31; Ofcom 9.5).

One row per appearance (for grouped faces, one per separate place on screen).
The position is the union of every box sampled inside that appearance, as fractions
of frame width and height, so it applies at any resolution. A row with no sampled position says so; the editor then
checks the whole frame. The list is a starting point for review, never an
instruction: compliance decides what is actually obscured.

Timecode follows SMPTE non-drop-frame counting, frame count =
((HH*60 + MM)*60 + SS)*fps + FF (SMPTE EG 40; the same arithmetic as FFmpeg's
libavutil/timecode.c). It is produced only for integer frame rates (25 fps
in the UK). Fractional NTSC rates need drop-frame counting, which is not
implemented, so those rows carry seconds only.

CSV cells that start with ``= + - @``, tab or carriage return are prefixed with
a single quote and every field is quoted (OWASP "CSV Injection"), because
labels come from third-party models and web pages.
"""

from __future__ import annotations

import csv
import io

from pydantic import BaseModel

from .models import Box, ClearanceStatus, Finding, FindingType, Report, Severity, TimeRange

# A box sampled this close outside an appearance still describes it: frames are
# sampled at most every 2 s, so a box can sit just outside the merged range.
BOX_TOLERANCE_S = 1.0
_OBSCURE_SEVERITIES = {Severity.WARN, Severity.HIGH}
_CSV_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")

CSV_COLUMNS = [
    "finding_id", "type", "label", "clearance", "rules",
    "start_s", "end_s", "start_tc", "end_tc",
    "x", "y", "w", "h", "position",
]


class RedactionRow(BaseModel):
    finding_id: str
    finding_type: FindingType
    label: str
    clearance: ClearanceStatus
    rules: list[str]
    start_s: float
    end_s: float
    start_tc: str | None
    end_tc: str | None
    box: Box | None  # union over the appearance; ``t_s`` is the appearance start


class RedactionList(BaseModel):
    job_id: str
    title: str
    fps: float | None
    timecode_supported: bool
    rows: list[RedactionRow]


def timecode(seconds: float, fps: float | None) -> str | None:
    """SMPTE non-drop timecode ``HH:MM:SS:FF``; ``None`` for unknown or fractional rates."""
    if fps is None or fps <= 0 or abs(fps - round(fps)) > 1e-6:
        return None
    rate = int(round(fps))
    frames = int(round(max(seconds, 0.0) * rate))
    ff = frames % rate
    total_s = frames // rate
    return f"{total_s // 3600:02d}:{total_s // 60 % 60:02d}:{total_s % 60:02d}:{ff:02d}"


def _needs_obscuring(finding: Finding) -> bool:
    if finding.finding_type is FindingType.PERSON:
        possible_minor = any(fl.rule_id.startswith("CHD-") or fl.rule_id == "HSE-04" for fl in finding.flags)
        return possible_minor or finding.clearance not in (ClearanceStatus.LIKELY_CLEARED,
                                                           ClearanceStatus.NOT_REQUIRED)
    if finding.finding_type in (FindingType.LOGO, FindingType.ARTWORK):
        return any(fl.severity in _OBSCURE_SEVERITIES for fl in finding.flags)
    return False  # locations and music cannot be blurred


def _union(boxes: list[Box], span: TimeRange) -> Box | None:
    inside = [b for b in boxes
              if span.start_s - BOX_TOLERANCE_S <= b.t_s <= span.end_s + BOX_TOLERANCE_S]
    if not inside:
        return None
    x0 = min(b.x for b in inside)
    y0 = min(b.y for b in inside)
    x1 = max(b.x + b.w for b in inside)
    y1 = max(b.y + b.h for b in inside)
    return Box(t_s=span.start_s, x=round(x0, 4), y=round(y0, 4),
               w=round(min(x1, 1.0) - x0, 4), h=round(min(y1, 1.0) - y0, 4))


def _positions(finding: Finding, span: TimeRange) -> list[Box | None]:
    """One position per appearance; for a finding that gathers several faces, one per separate place on
    screen, so that two people at opposite sides do not become one box across the whole picture."""
    if "grouped" not in finding.attributes:
        return [_union(finding.boxes, span)]
    places: list[list[Box]] = []
    for box in finding.boxes:
        if not span.start_s - BOX_TOLERANCE_S <= box.t_s <= span.end_s + BOX_TOLERANCE_S:
            continue
        touching = [p for p in places if any(_touch(box, other) for other in p)]
        places = [p for p in places if p not in touching] + [[box, *(b for p in touching for b in p)]]
    return [_union(place, span) for place in places] or [None]


def _touch(a: Box, b: Box) -> bool:
    return a.x < b.x + b.w and b.x < a.x + a.w and a.y < b.y + b.h and b.y < a.y + a.h


def build_redaction_list(report: Report) -> RedactionList:
    fps = report.media.fps
    rows: list[RedactionRow] = []
    for finding in report.findings:
        if not _needs_obscuring(finding):
            continue
        rules = sorted({fl.rule_id for fl in finding.flags})
        for span, box in ((s, b) for s in finding.appearances for b in _positions(finding, s)):
            rows.append(RedactionRow(
                finding_id=finding.finding_id,
                finding_type=finding.finding_type,
                label=finding.label,
                clearance=finding.clearance,
                rules=rules,
                start_s=span.start_s,
                end_s=span.end_s,
                start_tc=timecode(span.start_s, fps),
                end_tc=timecode(span.end_s, fps),
                box=box,
            ))
    rows.sort(key=lambda r: (r.start_s, r.finding_id))
    return RedactionList(job_id=report.job_id, title=report.title, fps=fps,
                         timecode_supported=timecode(0.0, fps) is not None, rows=rows)


def _safe_cell(value: str) -> str:
    return "'" + value if value.startswith(_CSV_TRIGGERS) else value


def to_csv(redactions: RedactionList) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    writer.writerow(CSV_COLUMNS)
    for r in redactions.rows:
        b = r.box
        writer.writerow([
            _safe_cell(r.finding_id), r.finding_type.value, _safe_cell(r.label),
            r.clearance.value, " ".join(r.rules),
            f"{r.start_s:.3f}", f"{r.end_s:.3f}", r.start_tc or "", r.end_tc or "",
            *(("", "", "", "") if b is None else
              (f"{b.x:.4f}", f"{b.y:.4f}", f"{b.w:.4f}", f"{b.h:.4f}")),
            "unknown - check whole frame" if b is None else "frame fraction, top-left origin",
        ])
    return buf.getvalue()
