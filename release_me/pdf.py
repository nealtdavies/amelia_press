"""The reviewer's PDF report.

Built from the same report and review state as the web page, so the two cannot
disagree. A PDF made before every category is signed is marked DRAFT on every
page; once all six are signed against this exact analysis it is marked FINAL.

WeasyPrint (https://doc.courtbouillon.org/weasyprint/) turns the HTML into the PDF.
It needs the Pango system library; ``PdfUnavailable`` is raised if that is missing so
the rest of the application keeps working.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from jinja2 import Environment, PackageLoader, select_autoescape

from .models import Finding, Report
from .review import CATEGORY_LABELS, Bucket, ReviewState
from .rules import RULES

_env = Environment(
    loader=PackageLoader("release_me", "templates"),
    autoescape=select_autoescape(["html"]),
)

_BUCKET_TEXT = {Bucket.ACTION_REQUIRED: "Action required", Bucket.NEEDS_REVIEW: "Needs review",
                Bucket.CLEARED: "Cleared"}
_SCAN_TEXT = {"uncleared": "Uncleared", "needs_review": "Needs review",
              "likely_cleared": "Likely cleared", "not_required": "Not required"}
_SEVERITY_ORDER = {"high": 0, "warn": 1, "info": 2}
MAX_TIMECODES = 8  # a logo seen hundreds of times must not print hundreds of ranges


class PdfUnavailable(RuntimeError):
    """WeasyPrint or one of its system libraries is not installed."""


def _hms(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def _stamp(moment: datetime) -> str:
    return moment.strftime("%d %b %Y %H:%M UTC")


def _times(finding: Finding) -> str:
    spans = [f"{_hms(a.start_s)}–{_hms(a.end_s)}" for a in finding.appearances]
    if not spans:
        return "—"
    extra = len(spans) - MAX_TIMECODES
    shown = ", ".join(spans[:MAX_TIMECODES])
    return f"{shown} (+{extra} more, see the blur list)" if extra > 0 else shown


def _finding_row(finding: Finding, state: ReviewState) -> dict[str, Any]:
    decision = state.decisions.get(finding.finding_id)
    flags = sorted(finding.flags, key=lambda f: _SEVERITY_ORDER[f.severity.value])
    return {
        "id": finding.finding_id,
        "label": finding.label,
        "times": _times(finding),
        "scan": f"{_SCAN_TEXT[finding.clearance.value]}, {round(finding.confidence * 100)}%",
        "status": _BUCKET_TEXT[state.buckets[finding.finding_id]],
        "bucket": state.buckets[finding.finding_id].value,
        "decision": decision,
        "flags": [{"rule_id": f.rule_id, "severity": f.severity.value, "message": f.message}
                  for f in flags],
        "match": (f"{finding.release_match.full_name} ({finding.release_match.release_id})"
                  if finding.release_match else None),
    }


def render_pdf_html(report: Report, state: ReviewState, generated_at: datetime) -> str:
    overview = state.overview
    cited = {flag.rule_id for f in report.findings for flag in f.flags}
    sections = []
    for row in overview.categories:
        members = [f for f in report.findings if state.categories[f.finding_id] is row.category]
        members.sort(key=lambda f: (f.appearances[0].start_s if f.appearances else 0.0))
        sections.append({"overview": row,
                         "findings": [_finding_row(f, state) for f in members]})
    outstanding = [(CATEGORY_LABELS[state.categories[f.finding_id]], f)
                   for f in report.findings if state.buckets[f.finding_id] is not Bucket.CLEARED]
    return _env.get_template("report_pdf.html").render(
        report=report, overview=overview, sections=sections,
        final=overview.complete,
        outstanding=[{"category": c, "id": f.finding_id, "label": f.label,
                      "status": _BUCKET_TEXT[state.buckets[f.finding_id]]} for c, f in outstanding],
        rules=[r for rid, r in RULES.items() if rid in cited],
        audit=state.audit,
        duration=_hms(report.media.duration_s),
        generated=_stamp(generated_at), analysed=_stamp(report.generated_at),
        stamp=_stamp,
    )


def _refuse_fetch(url: str, *_: object, **__: object) -> None:
    raise ValueError(f"The PDF never loads external resources ({url[:60]})")


def render_pdf(report: Report, state: ReviewState, generated_at: datetime) -> bytes:
    try:
        from weasyprint import HTML  # imported here: it loads Pango at import time
    except (ImportError, OSError) as exc:
        raise PdfUnavailable(f"PDF export is unavailable on this server: {exc}") from exc
    html = render_pdf_html(report, state, generated_at)
    return HTML(string=html, url_fetcher=_refuse_fetch).write_pdf()

