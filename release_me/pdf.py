"""The reviewer's PDF report.

Built from the same report and review state as the web page, so the two cannot
disagree. A PDF made before every category is signed is marked DRAFT on every
page; once all are signed against this exact analysis it is marked FINAL.

WeasyPrint (https://doc.courtbouillon.org/weasyprint/) turns the HTML into the PDF.
It needs the Pango system library; ``PdfUnavailable`` is raised if that is missing so
the rest of the application keeps working.
"""

from __future__ import annotations

import re
from base64 import b64encode
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Any

from jinja2 import Environment, PackageLoader, select_autoescape

from .models import Finding, FindingType, Report, Severity
from .review import CATEGORY_LABELS, Bucket, ReviewState
from .rules import RULES
from .showdata import clock_note, file_facts
from .shots import ShotSet, build_shots
from .summary import key_points, screen_seconds, split_notices, visits

_env = Environment(
    loader=PackageLoader("release_me", "templates"),
    autoescape=select_autoescape(["html"]),
)

# The site's typeface, carried inside the PDF so it looks the same everywhere: (data, the letters it covers).
_FONTS = [(b64encode(resources.files("release_me").joinpath("assets", name).read_bytes()).decode(), letters)
          for name, letters in (("mona-sans.woff2", "U+0000-00FF, U+2000-206F, U+20AC, U+2122"),
                                ("mona-sans-ext.woff2", "U+0100-02BA, U+1E00-1E9F, U+1EF2-1EFF"))]
_BUCKET_TEXT = {Bucket.ACTION_REQUIRED: "Needs action", Bucket.NEEDS_REVIEW: "To check",
                Bucket.CLEARED: "Cleared"}
_SCAN_TEXT = {"uncleared": "Uncleared", "needs_review": "Needs review",
              "likely_cleared": "Likely cleared", "not_required": "Not required"}
_SEVERITY_ORDER = {"high": 0, "warn": 1, "info": 2}
MAX_TIMECODES = 6  # a logo seen hundreds of times must not print hundreds of ranges
EXAMPLES_PER_SIGNOFF = 3
MAX_EVIDENCE = 8  # for a row that gathers several things, what each one is
_STANCE_TEXT = {"supports": "Agrees", "contradicts": "Disagrees"}


class PdfUnavailable(RuntimeError):
    """WeasyPrint or one of its system libraries is not installed."""


def _hms(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def _stamp(moment: datetime) -> str:
    return moment.strftime("%d %b %Y %H:%M UTC")


def _times(finding: Finding) -> str:
    spans = [f"{_hms(a.start_s)}–{_hms(a.end_s)}" if int(a.end_s) > int(a.start_s) else _hms(a.start_s)
             for a in visits(finding)]
    if not spans:
        return "—"
    extra = len(spans) - MAX_TIMECODES
    shown = ", ".join(spans[:MAX_TIMECODES])
    return f"{shown} (+{extra} more, see the blur list)" if extra > 0 else shown


def _sources(finding: Finding) -> list[dict[str, str | None]]:
    """Every source behind a fact: what it says about it, who published it and a link to the page."""
    if finding.finding_type is not FindingType.FACT:
        return []
    return [{"says": _STANCE_TEXT.get(e.kind.rpartition("_")[2]), "detail": e.detail,
             "link": e.source_url if (e.source_url or "").startswith(("https://", "http://")) else None}
            for e in finding.evidence]


def _finding_row(finding: Finding, state: ReviewState, shots: ShotSet) -> dict[str, Any]:
    decision = state.decisions.get(finding.finding_id)
    flags = sorted(finding.flags, key=lambda f: _SEVERITY_ORDER[f.severity.value])
    return {
        "id": finding.finding_id,
        "label": finding.label,
        "times": _times(finding),
        # A face has no confidence of its own: only a match to a release does.
        "scan": _SCAN_TEXT[finding.clearance.value] + (
            f", {round(finding.confidence * 100)}%"
            if (finding.finding_type is not FindingType.PERSON or finding.release_match)
            # A name the reviewer gave, or a fact never searched, has no score from the scan.
            and not {"named_by", "not_searched"} & finding.attributes.keys() else ""),
        "status": _BUCKET_TEXT[state.buckets[finding.finding_id]],
        "bucket": state.buckets[finding.finding_id].value,
        "decision": decision,
        "flags": [{"rule_id": f.rule_id, "severity": f.severity.value, "message": f.message}
                  for f in flags if f.severity is not Severity.INFO],
        "noted": ", ".join(f.rule_id for f in flags if f.severity is Severity.INFO),
        "evidence": [e.detail for e in finding.evidence[:MAX_EVIDENCE]] if "grouped" in finding.attributes else [],
        "sources": _sources(finding),
        "no_trusted_source": finding.attributes.get("no_trusted_source") == "yes",
        "match": (f"{finding.release_match.full_name} ({finding.release_match.release_id})"
                  if finding.release_match else None),
        "named_by": finding.attributes.get("named_by"),
        "shot": shots.images.get(finding.finding_id),
        "shot_caption": shots.captions.get(finding.finding_id),
    }


def render_pdf_html(report: Report, state: ReviewState, generated_at: datetime,
                    shots: ShotSet | None = None, *, footage: str | None = None) -> str:
    shots = shots or ShotSet({}, {}, 0, 0)
    overview = state.overview
    labels = {f.finding_id: f.label for f in report.findings}
    # Example pictures for each sign-off box. ``shots.images`` is in priority order, so the
    # first few per category are the children / high-severity / unresolved ones.
    examples: dict[str, list[dict[str, str]]] = {c.value: [] for c in CATEGORY_LABELS}
    for fid, src in shots.images.items():
        bucket = examples[state.categories[fid].value]
        if len(bucket) < EXAMPLES_PER_SIGNOFF:
            bucket.append({"id": fid, "label": labels[fid], "src": src})
    cited = {flag.rule_id for f in report.findings for flag in f.flags}
    sections = []
    for row in overview.categories:
        members = [f for f in report.findings if state.categories[f.finding_id] is row.category]
        members.sort(key=lambda f: (min((_SEVERITY_ORDER[x.severity.value] for x in f.flags), default=1),
                                    -screen_seconds(f)))
        sections.append({"overview": row,
                         "findings": [_finding_row(f, state, shots) for f in members]})
    outstanding = [(CATEGORY_LABELS[state.categories[f.finding_id]], f)
                   for f in report.findings if state.buckets[f.finding_id] is not Bucket.CLEARED]
    gaps, scan_notes = split_notices(report.notices)
    signed = [c.signoff for c in overview.categories if c.signoff and not c.signoff_stale]
    return _env.get_template("report_pdf.html").render(
        key_points=key_points(report), gaps=gaps, scan_notes=scan_notes, footage=footage,
        report=report, overview=overview, sections=sections,
        final=overview.complete,
        outstanding=[{"category": c, "id": f.finding_id, "label": f.label,
                      "status": _BUCKET_TEXT[state.buckets[f.finding_id]]} for c, f in outstanding],
        rules=[r for rid, r in RULES.items() if rid in cited],
        examples=examples, shots_eligible=shots.eligible, shots_omitted=shots.omitted,
        shots_shown=len(shots.images),
        audit=state.audit, file_facts=file_facts(report), clock_note=clock_note(report),
        who_signed=("Each name is that of the signed-in account." if signed and all(s.user_id for s in signed) else
                    "Names typed without signing in are not an authenticated identity." if signed else ""),
        duration=_hms(report.media.duration_s),
        generated=_stamp(generated_at), analysed=_stamp(report.generated_at),
        stamp=_stamp, fonts=_FONTS,
    )


def pdf_of(html: str) -> bytes:
    """A finished HTML page as a PDF. Only its embedded ``data:`` pictures and type may load."""
    try:
        from weasyprint import HTML, URLFetcher  # imported here: it loads Pango at import time
    except (ImportError, OSError) as exc:
        raise PdfUnavailable(f"PDF export is unavailable on this server: {exc}") from exc
    return HTML(string=html, url_fetcher=URLFetcher(allowed_protocols={"data"})).write_pdf()


_PAGE_LINK = re.compile(r'<a href="/[^"]*">(.*?)</a>', re.DOTALL)


def render_agreement_pdf(text: str, **details: object) -> bytes:
    """The agreement as a document to file or send to a lawyer. ``text`` is exactly what is accepted on screen;
    links to other pages of the website are left as their words, which is all that means anything on paper."""
    html = _env.get_template("agreement_pdf.html").render(text=_PAGE_LINK.sub(r"\1", text), fonts=_FONTS,
                                                          **details)
    return pdf_of(html)


def render_pdf(report: Report, state: ReviewState, generated_at: datetime,
               frames_dir: Path | None = None, *, footage: str | None = None) -> bytes:
    """The PDF as bytes. ``frames_dir`` holds the sampled frames used for the screenshots; ``footage`` says why
    there are none, when they have been deleted."""
    return pdf_of(render_pdf_html(report, state, generated_at, build_shots(report, state, frames_dir),
                                  footage=footage))

