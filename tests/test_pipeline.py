from pathlib import Path

from release_me.models import ClearanceStatus, FindingType
from release_me.pipeline import MOCK_NOTICE, run_pipeline
from release_me.providers import get_provider_set
from release_me.releases import parse_releases
from release_me.report import render_html


def _run(sample_video: Path, sample_releases: Path, tmp_path: Path, public: bool = True,
         budget: float = 6.0):
    return run_pipeline(
        job_id="test", title="Test Show", video=sample_video, work_dir=tmp_path,
        releases=parse_releases(sample_releases), providers=get_provider_set("mock"),
        scene_threshold=0.4, allow_public_figures=public, budget_usd=budget,
    )


def test_pipeline_end_to_end(sample_video: Path, sample_releases: Path, tmp_path: Path) -> None:
    report = _run(sample_video, sample_releases, tmp_path)
    assert MOCK_NOTICE in report.notices
    types = {f.finding_type for f in report.findings}
    assert types == set(FindingType)
    people = {f.label: f for f in report.findings if f.finding_type is FindingType.PERSON}
    assert people["Jane Smith"].clearance is ClearanceStatus.LIKELY_CLEARED   # face + age
    assert people["Tom Okafor"].clearance is ClearanceStatus.NEEDS_REVIEW     # caption only
    assert people["Priya Patel"].clearance is ClearanceStatus.UNCLEARED       # release unsigned
    assert people["Unidentified person 4"].clearance is ClearanceStatus.UNCLEARED
    assert people["Example Public Figure"].clearance is ClearanceStatus.NEEDS_REVIEW
    location = next(f for f in report.findings if f.finding_type is FindingType.LOCATION)
    assert location.clearance is ClearanceStatus.LIKELY_CLEARED  # matched location release R0004
    music = {f.attributes["category"]: f for f in report.findings if f.finding_type is FindingType.MUSIC}
    assert music["commercial"].clearance is ClearanceStatus.UNCLEARED
    assert [r.release_id for r in report.unmatched_releases] == ["R0005"]


def test_public_figure_recognition_can_be_disabled(sample_video: Path, sample_releases: Path,
                                                   tmp_path: Path) -> None:
    report = _run(sample_video, sample_releases, tmp_path, public=False)
    assert not any(f.attributes.get("identified_as") == "public figure" for f in report.findings)


def test_report_html_escapes_untrusted_text(sample_video: Path, sample_releases: Path,
                                            tmp_path: Path) -> None:
    report = _run(sample_video, sample_releases, tmp_path)
    report.title = "<script>alert(1)</script>"
    report.findings[0].label = "</script><img src=x onerror=alert(1)>"
    html = render_html(report)
    assert "<script>alert(1)</script>" not in html
    assert "</script><img" not in html


def test_report_includes_cost_within_budget(sample_video: Path, sample_releases: Path,
                                            tmp_path: Path) -> None:
    report = _run(sample_video, sample_releases, tmp_path)
    assert report.cost is not None
    assert 0 < report.cost.total_usd <= 6.0
    assert report.frames_unique <= report.frames_sampled
    assert "Processing cost" in render_html(report)


def test_tight_budget_trims_paid_stages(sample_video: Path, sample_releases: Path,
                                        tmp_path: Path) -> None:
    # Fixed costs for the 6 s clip: compute 0.05 h ($0.01785) + transcribe 6 s ($0.0006).
    report = _run(sample_video, sample_releases, tmp_path, budget=0.019)
    assert report.cost is not None and report.cost.trimmed
    assert report.cost.total_usd <= 0.019
    assert any("Budget cap" in n for n in report.notices)
