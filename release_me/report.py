"""Render a Report to a self-contained interactive HTML page."""

from __future__ import annotations

from collections import Counter

from jinja2 import Environment, PackageLoader, select_autoescape

from .models import Report

_env = Environment(
    loader=PackageLoader("release_me", "templates"),
    autoescape=select_autoescape(["html"]),
)


def summarise(report: Report) -> dict[str, dict[str, int]]:
    by_type = Counter(f.finding_type.value for f in report.findings)
    by_status = Counter(f.clearance.value for f in report.findings)
    return {"by_type": dict(by_type), "by_status": dict(by_status)}


def render_html(report: Report, frame_url_prefix: str | None = None) -> str:
    return _env.get_template("report.html").render(
        report=report,
        summary=summarise(report),
        report_json=report.model_dump(mode="json"),
        frame_url_prefix=frame_url_prefix,
    )
