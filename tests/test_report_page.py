"""The report page: assets, data handed to the browser, and read-only vs review mode."""

import json
import re
from importlib import resources
from pathlib import Path

import pytest

from release_me.icons import ICONS
from release_me.models import (
    ClearanceStatus,
    Finding,
    FindingType,
    MediaInfo,
    Report,
    RuleFlag,
    Severity,
    TimeRange,
)
from release_me.report import render_html
from release_me.review import Category, ReviewStore
from release_me.storage import JobStore


def _report(width=1280, height=720) -> Report:
    finding = Finding(
        finding_id="F1", finding_type=FindingType.PERSON, label="Amy", confidence=0.9,
        clearance=ClearanceStatus.UNCLEARED, appearances=[TimeRange(start_s=1, end_s=3)],
        flags=[RuleFlag(rule_id="HSE-01", severity=Severity.HIGH, message="Treated as a child.")])
    return Report(job_id="j1", title="Market Day", provider_set="mock", findings=[finding],
                  media=MediaInfo(duration_s=3725, fps=25, has_audio=True, width=width, height=height))


def _data(html: str) -> dict:
    match = re.search(r'<script id="report-data" type="application/json">(.*?)</script>', html, re.S)
    assert match, "page data block missing"
    return json.loads(match.group(1))


@pytest.mark.parametrize("name", ["brand.css", "site.css", "site.js", "report.css", "report.js"])
def test_assets_ship_with_the_package_and_cannot_break_out_of_their_tag(name: str) -> None:
    text = resources.files("release_me").joinpath("templates", name).read_text("utf-8")
    assert text.strip()
    assert "</script" not in text.lower() and "</style" not in text.lower()


def _icon_names(js: str, html: str) -> set[str]:
    """Every icon name the page can ask for: icon("x"), icon(a ? "x" : "y"), step(1, "x", ...)."""
    names: set[str] = set()
    for argument in re.findall(r"icon\(([^()]*)\)", js + html):
        names |= set(re.findall(r'"([a-z0-9-]+)"', argument))
    return names | set(re.findall(r'step\(-?1, "([a-z0-9-]+)"', js))


def test_every_icon_the_site_uses_is_defined_and_none_is_left_over() -> None:
    templates = resources.files("release_me").joinpath("templates")
    pages = "".join(t.read_text("utf-8") for t in templates.iterdir() if t.name.endswith(".html"))
    assert _icon_names(templates.joinpath("report.js").read_text("utf-8"), pages) == set(ICONS)


def test_a_category_the_scan_never_looked_at_is_not_shown_as_clear() -> None:
    report = _report()
    notices = ["Music was NOT identified: no music recognition service is connected.",
               "Facts stated in the programme were NOT checked: no fact-checking service is connected (HSE-03)."]
    page = _data(render_html(report.model_copy(update={"notices": notices})))
    missed = {c["id"]: c["not_checked"] for c in page["categories"]}
    assert missed.pop("audio") == notices[0] and missed.pop("facts") == notices[1] and not any(missed.values())
    assert not any(c["not_checked"] for c in _data(render_html(report))["categories"])


def test_read_only_page_has_no_review_controls() -> None:
    page = render_html(_report())
    data = _data(page)
    assert data["review_enabled"] is False
    assert 'id="to-signoff"' not in page and 'id="pdf-link"' not in page
    assert data["review"]["buckets"] == {"F1": "needs_review"}
    assert data["review"]["categories"] == {"F1": "children"}  # server decides, page doesn't


def test_review_page_has_signoff_pdf_link_and_review_copy(tmp_path: Path) -> None:
    jobs = JobStore(tmp_path)
    report = _report()
    jobs.job_dir("j1").mkdir(parents=True)
    jobs.save_report(report)
    page = render_html(
        report, frame_url_prefix="/f/", redaction_url="/r", review=ReviewStore(jobs).state(report),
        review_url="/api/jobs/j1/review", proxy_url="/api/jobs/j1/proxy", pdf_url="/api/jobs/j1/report.pdf")
    data = _data(page)
    assert data["review_enabled"] is True
    assert 'id="to-signoff"' in page and 'href="/api/jobs/j1/report.pdf"' in page
    assert '<video id="player" src="/api/jobs/j1/proxy"' in page and 'id="still"' not in page
    assert [c["id"] for c in data["categories"]] == [c.value for c in Category]
    assert data["rules"]["HSE-01"]["clause"]  # flags can quote their rule in the page
    assert "01:02:05" in page  # 3725 s shown as a timecode


def test_without_a_review_copy_the_page_shows_stills() -> None:
    page = render_html(_report(), frame_url_prefix="/f/")
    assert '<img id="still" src="/f/0"' in page and "<video" not in page
    assert "No review copy was kept" in page


def test_frame_keeps_the_programme_aspect_ratio() -> None:
    assert "--ar: 1280 / 720" in render_html(_report())
    assert "--ar: 16 / 9" in render_html(_report(width=None, height=None))
