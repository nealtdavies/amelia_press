"""Render a Report to a self-contained interactive HTML page."""

from __future__ import annotations

from collections import Counter

from jinja2 import Environment, PackageLoader, select_autoescape

from .models import Report
from .redaction import build_redaction_list
from .rules import RULES
from .series import SeriesReport

_env = Environment(
    loader=PackageLoader("release_me", "templates"),
    autoescape=select_autoescape(["html"]),
)


def summarise(report: Report) -> dict[str, dict[str, int]]:
    by_type = Counter(f.finding_type.value for f in report.findings)
    by_status = Counter(f.clearance.value for f in report.findings)
    return {"by_type": dict(by_type), "by_status": dict(by_status)}


def _rules_cited(rule_ids: set[str]) -> list[dict[str, str]]:
    """Rules flagged, plus their parallels in other codes, in registry order."""
    wanted = set(rule_ids)
    for rid in rule_ids:
        wanted.update(RULES[rid].parallels)
    return [{"rule_id": r.rule_id, "title": r.title, "source": r.source, "clause": r.clause}
            for rid, r in RULES.items() if rid in wanted]


def render_html(
    report: Report,
    frame_url_prefix: str | None = None,
    redaction_url: str | None = None,
) -> str:
    cited = {fl.rule_id for f in report.findings for fl in f.flags}
    return _env.get_template("report.html").render(
        report=report,
        summary=summarise(report),
        report_json=report.model_dump(mode="json"),
        frame_url_prefix=frame_url_prefix,
        redaction_url=redaction_url,
        redaction_rows=len(build_redaction_list(report).rows),
        rules_cited=_rules_cited(cited),
    )


def render_series_html(series: SeriesReport) -> str:
    cited = {fl.rule_id for b in series.brands for fl in b.flags}
    return _env.get_template("series.html").render(
        series=series, rules_cited=_rules_cited(cited)
    )
