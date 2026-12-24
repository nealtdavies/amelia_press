"""Render a Report to an interactive HTML page: one question at a time, with the full list one tap away."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from importlib import resources

from jinja2 import Environment, PackageLoader, select_autoescape
from markupsafe import Markup

from .icons import ICONS, svg
from .models import ReleaseRecord, Report
from .redaction import build_redaction_list
from .review import CATEGORY_LABELS, Category, ReviewState, static_state
from .rules import RULES
from .series import SeriesReport
from .shots import close_up
from .showdata import clock_note, file_facts
from .summary import key_points, split_notices, visits

_env = Environment(
    loader=PackageLoader("release_me", "templates"),
    autoescape=select_autoescape(["html"]),
)
_env.globals["icon"] = lambda name, size=16: Markup(svg(name, size))


def _asset(name: str) -> Markup:
    """A static file shipped with the templates (our own CSS or JS, never user input)."""
    return Markup(resources.files("release_me").joinpath("templates", name).read_text("utf-8"))


def _hms(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def _length_text(seconds: float) -> str:
    total = int(round(seconds))
    hours, minutes, secs = total // 3600, total % 3600 // 60, total % 60
    return f"{hours}h {minutes:02d}m {secs:02d}s" if hours else f"{minutes}m {secs:02d}s"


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


def _not_checked(category: Category, notices: list[str]) -> str | None:
    """The notice saying a whole category was not looked at, so an empty list is never taken for a clear one."""
    opening = {Category.AUDIO: "Music was NOT", Category.FACTS: "Facts stated in the programme were NOT"}.get(category)
    return next((n for n in notices if opening and n.startswith(opening)), None)


def _close_ups(report: Report, aspect: float) -> dict[str, dict[str, object]]:
    """Where each finding's card gets its picture, and where on that picture the thing itself is."""
    found = {f.finding_id: close_up(f, report.frame_times, aspect) for f in report.findings}
    return {fid: {"path": f"{c.frame_index}/close-up?" + "&".join(
                      f"{k}={v:.4f}" for k, v in zip("xywh", c.area, strict=True)),
                  "ratio": round(c.area[2] * aspect / c.area[3], 4),
                  "mark": c.mark and [round(100 * v, 2) for v in c.mark]}
            for fid, c in found.items() if c is not None}


def render_html(
    report: Report,
    frame_url_prefix: str | None = None,
    redaction_url: str | None = None,
    *,
    review: ReviewState | None = None,
    review_url: str | None = None,
    proxy_url: str | None = None,
    pdf_url: str | None = None,
    home_url: str = "/",
    episode_url: str | None = None,
    signed_in_as: str | None = None,
    released: Sequence[ReleaseRecord] = (),
    show_cost: bool = False,
) -> str:
    """The interactive report page.

    With ``review`` and ``review_url`` the reviewer can decide, sign off and download the PDF.
    Without them the page is read-only (an empty review stands in so the layout is the same).
    ``released`` is everyone the production holds a release for, to choose from when naming a person.
    ``show_cost`` adds what the scan cost us to run: for our own eyes, never a customer's.
    """
    if not show_cost:
        report = report.model_copy(update={"cost": None})
    cited = {fl.rule_id for f in report.findings for fl in f.flags}
    rules_cited = _rules_cited(cited)
    review_enabled = review is not None and review_url is not None
    state = review if review is not None else static_state(report)
    urls = {"home": home_url, "episode": episode_url, "frames": frame_url_prefix, "proxy": proxy_url,
            "review": review_url, "redactions": redaction_url, "pdf": pdf_url}
    width, height = report.media.width, report.media.height
    page = {
        "report": report.model_dump(mode="json"),
        "review": state.model_dump(mode="json"),
        "review_enabled": review_enabled,
        "signed_in_as": signed_in_as,
        "released": [{"id": r.release_id, "name": r.full_name, "signed": r.signed,
                      "about": ", ".join(x for x in (r.profession, f"aged {r.age}" if r.age is not None else None)
                                         if x)} for r in released],
        "rules": {r["rule_id"]: r for r in rules_cited},
        "categories": [{"id": c.value, "label": label, "not_checked": _not_checked(c, report.notices)}
                       for c, label in CATEGORY_LABELS.items()],
        "icons": ICONS,
        "key_points": [p.model_dump(mode="json") for p in key_points(report)],
        "close_ups": _close_ups(report, width / height if width and height else 16 / 9) if frame_url_prefix else {},
        "visits": {f.finding_id: [[a.start_s, a.end_s] for a in visits(f)] for f in report.findings},
        "urls": urls,
    }
    gaps, scan_notes = split_notices(report.notices)
    return _env.get_template("report.html").render(
        report=report, page=page, urls=urls, review_enabled=review_enabled,
        title=report.title, css=_asset("brand.css"), page_css=_asset("report.css"), js=_asset("report.js"),
        redaction_rows=len(build_redaction_list(report).rows),
        rules_cited=rules_cited, gaps=gaps, scan_notes=scan_notes,
        duration_text=_length_text(report.media.duration_s),
        timecode_total=_hms(report.media.duration_s),
        file_facts=file_facts(report), clock_note=clock_note(report),
        aspect=f"{width} / {height}" if width and height else "16 / 9",
    )


def render_series_html(series: SeriesReport) -> str:
    cited = {fl.rule_id for b in series.brands for fl in b.flags}
    return _env.get_template("series.html").render(
        series=series, rules_cited=_rules_cited(cited), title=series.series,
        css=_asset("brand.css"), page_css=_asset("site.css")
    )
