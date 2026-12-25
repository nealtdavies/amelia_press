"""The reviewer's PDF: draft/final marking, content, escaping and the download endpoint."""

import shutil
import subprocess
from datetime import datetime, UTC
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from release_me.api import create_app
from release_me.config import Settings
from release_me.models import (
    ClearanceStatus,
    Evidence,
    Finding,
    FindingType,
    MediaInfo,
    Report,
    RuleFlag,
    Severity,
    TimeRange,
)
from release_me.pdf import MAX_TIMECODES, render_pdf, render_pdf_html
from release_me.review import Category, Decision, Reviewer, ReviewStore
from release_me.storage import JobStore

WHEN = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
ALEX = Reviewer(name="Alex Reviewer", initials="ar")


def _finding(fid, ftype=FindingType.LOGO, clearance=ClearanceStatus.NEEDS_REVIEW, spans=1,
             label="Example Cola", flags=()):
    return Finding(
        finding_id=fid, finding_type=ftype, label=label, confidence=0.9, clearance=clearance,
        appearances=[TimeRange(start_s=i * 10.0, end_s=i * 10.0 + 4) for i in range(spans)],
        flags=[RuleFlag(rule_id=r, severity=s, message="Flag text.") for r, s in flags],
    )


def _setup(tmp_path: Path, findings: list[Finding]):
    jobs = JobStore(tmp_path)
    report = Report(job_id="j1", title="Market Day", provider_set="mock", findings=findings,
                    media=MediaInfo(duration_s=125, fps=25, has_audio=True, width=1280, height=720))
    jobs.job_dir("j1").mkdir(parents=True)
    jobs.save_report(report)
    return ReviewStore(jobs), report


def test_unsigned_review_is_marked_draft_on_every_page(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_finding("F1")])
    html = render_pdf_html(report, store.state(report), WHEN)
    assert "DRAFT: review incomplete" in html and "FINAL" not in html.replace("FINAL: every", "")
    assert "0 of 8 categories signed" in html


def test_fully_signed_review_is_marked_final_and_shows_who_signed(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_finding("F1", flags=(("BRD-01", Severity.HIGH),))])
    store.decide(report, "F1", Decision.CLEARED, "Cleared with the brand owner.", ALEX)
    for category in Category:
        store.sign_off(report, category, ALEX, confirm=True)
    state = store.state(report)
    html = render_pdf_html(report, state, WHEN)
    assert "FINAL: every category signed off by the reviewer" in html
    assert "DRAFT" not in html
    assert html.count("Alex Reviewer") >= 6 and "<b>AR</b>" in html
    assert "Cleared with the brand owner." in html
    assert state.overview.report_sha256 in html


def test_outstanding_findings_are_listed(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_finding("F1", clearance=ClearanceStatus.UNCLEARED)])
    html = render_pdf_html(report, store.state(report), WHEN)
    assert "<h2>Outstanding</h2>" in html and "<td>To check</td></tr></tbody>" in html
    store.decide(report, "F1", Decision.ACTION_REQUIRED, "Blur it", ALEX)
    assert "<td>Needs action</td></tr></tbody>" in render_pdf_html(report, store.state(report), WHEN)


def test_untrusted_text_is_escaped(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_finding("F1", label="<img src=x onerror=alert(1)>")])
    report.title = "<script>alert(1)</script>"
    store.decide(report, "F1", Decision.ACTION_REQUIRED, "<b>bold</b> & more", ALEX)
    html = render_pdf_html(report, store.state(report), WHEN)
    assert "<script>alert(1)</script>" not in html and "<img src=x" not in html
    assert "&lt;b&gt;bold&lt;/b&gt; &amp; more" in html


def _sourced_fact() -> Finding:
    fact = _finding("F001", FindingType.FACT, label="The town was founded in 1250.")
    fact.evidence = [
        Evidence(kind="source_supports", detail="GOV.UK: www.gov.uk", source_url="https://www.gov.uk/a"),
        Evidence(kind="unapproved_contradicts", detail="Not on your approved list: scarf.scot",
                 source_url="https://www.scarf.scot/b"),
        Evidence(kind="source_unclear", detail="NHS: <b>nhs</b>", source_url="javascript:alert(1)"),
    ]
    return fact


def test_a_cleared_fact_with_no_trusted_source_says_so(tmp_path: Path) -> None:
    plain, bare = _sourced_fact(), _sourced_fact()
    bare.finding_id = "F002"
    bare.clearance = ClearanceStatus.LIKELY_CLEARED
    bare.attributes["no_trusted_source"] = "yes"
    store, report = _setup(tmp_path, [plain, bare])
    html = render_pdf_html(report, store.state(report), datetime.now(UTC))
    assert html.count("<b>No trusted source</b>") == 1


def test_every_source_of_a_fact_is_listed_with_its_link(tmp_path: Path) -> None:
    logo = _finding("L001")
    logo.evidence = [Evidence(kind="web", detail="Seen on a shop front", source_url="https://example.com/x")]
    held = _finding("F002", FindingType.FACT, label="Corinne Slater keeps bees.")
    held.attributes["not_searched"] = "Corinne Slater"
    store, report = _setup(tmp_path, [_sourced_fact(), logo, held])
    html = render_pdf_html(report, store.state(report), WHEN)
    assert html.count("Needs review, 90%") == 2  # the fact never searched has no score
    assert '<b>Agrees:</b> GOV.UK: www.gov.uk <a href="https://www.gov.uk/a">Open source</a>' in html
    assert '<b class="against">Disagrees:</b> Not on your approved list: scarf.scot' in html
    assert "NHS: &lt;b&gt;nhs&lt;/b&gt;</div>" in html  # escaped, and no link for an address that is not the web
    assert "javascript:" not in html and "Seen on a shop front" not in html


@pytest.mark.skipif(shutil.which("pdfinfo") is None, reason="pdfinfo (poppler) is not installed")
def test_source_links_can_be_clicked_in_the_pdf(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_sourced_fact()])
    path = tmp_path / "facts.pdf"
    path.write_bytes(render_pdf(report, store.state(report), WHEN))
    links = subprocess.run(["pdfinfo", "-url", str(path)], capture_output=True, text=True, check=True).stdout
    assert "https://www.gov.uk/a" in links and "https://www.scarf.scot/b" in links and "javascript" not in links


def test_long_timecode_lists_are_capped(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_finding("F1", spans=MAX_TIMECODES + 5)])
    html = render_pdf_html(report, store.state(report), WHEN)
    assert "(+5 more, see the blur list)" in html and html.count("00:00:00–00:00:04") == 1


def test_pdf_bytes_are_a_real_a4_document(tmp_path: Path) -> None:
    store, report = _setup(tmp_path, [_finding("F1"), _finding("F2", FindingType.MUSIC)])
    pdf = render_pdf(report, store.state(report), WHEN)
    assert pdf.startswith(b"%PDF-") and len(pdf) > 5000
    if shutil.which("pdfinfo") and shutil.which("pdftotext"):
        pdf_path = tmp_path / "out.pdf"
        pdf_path.write_bytes(pdf)
        info = subprocess.run(["pdfinfo", str(pdf_path)], capture_output=True, text=True, check=True).stdout
        assert "A4" in info
        text = subprocess.run(["pdftotext", "-layout", str(pdf_path), "-"], capture_output=True,
                              text=True, check=True).stdout
        assert "Market Day" in text and "Example Cola" in text and "DRAFT" in text


def test_pdf_endpoint_returns_draft_then_final(tmp_path: Path, sample_video: Path,
                                               sample_releases: Path) -> None:
    base = Settings.from_env()
    client = TestClient(create_app(Settings(**{**base.__dict__, "data_dir": tmp_path})))
    with sample_video.open("rb") as v, sample_releases.open("rb") as r:
        job = client.post("/api/jobs", data={"title": "Market Day"},
                          files={"video": ("show.mp4", v, "video/mp4"),
                                 "releases": ("releases.csv", r, "text/csv")}).json()
    jid = job["job_id"]
    client.post(f"/api/jobs/{jid}/checkout")
    draft = client.get(f"/api/jobs/{jid}/report.pdf")
    assert draft.status_code == 200 and draft.headers["content-type"] == "application/pdf"
    assert draft.content.startswith(b"%PDF-")
    assert draft.headers["content-disposition"] == f'attachment; filename="release-me-{jid}-draft.pdf"'
    assert draft.headers["cache-control"] == "no-store"
    assert client.get("/api/jobs/nope/report.pdf").status_code == 404

    report = Report.model_validate(client.get(f"/api/jobs/{jid}/report").json())
    who = {"name": "Alex Reviewer", "initials": "AR"}
    for f in report.findings:
        client.post(f"/api/jobs/{jid}/review/decisions", json={
            "finding_ids": [f.finding_id], "decision": "cleared", "note": "ok", "reviewer": who})
    for c in Category:
        client.post(f"/api/jobs/{jid}/review/signoffs",
                    json={"category": c.value, "confirm": True, "reviewer": who})
    final = client.get(f"/api/jobs/{jid}/report.pdf")
    assert final.headers["content-disposition"].endswith('-final.pdf"')
    assert final.content != draft.content


def test_pdf_unavailable_gives_503(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                   sample_video: Path, sample_releases: Path) -> None:
    import release_me.api as api_module
    from release_me.pdf import PdfUnavailable

    def broken(*_args, **_kwargs):
        raise PdfUnavailable("PDF export is unavailable on this server: no Pango")

    monkeypatch.setattr(api_module, "render_pdf", broken)
    base = Settings.from_env()
    client = TestClient(create_app(Settings(**{**base.__dict__, "data_dir": tmp_path})))
    with sample_video.open("rb") as v:
        jid = client.post("/api/jobs", data={"title": "T"},
                          files={"video": ("s.mp4", v, "video/mp4")}).json()["job_id"]
    client.post(f"/api/jobs/{jid}/checkout")
    resp = client.get(f"/api/jobs/{jid}/report.pdf")
    assert resp.status_code == 503 and "no Pango" in resp.json()["detail"]


# ---- screenshots in the PDF


def _frames(directory: Path, count: int = 4) -> Path:
    from PIL import Image

    from release_me.shots import frame_path
    directory.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        Image.new("RGB", (960, 540), (40, 80 + i * 20, 120)).save(frame_path(directory, i), "JPEG")
    return directory


def _with_boxes(fid, spans=1, box_t=2.0, **kwargs):
    from release_me.models import Box
    finding = _finding(fid, spans=spans, **kwargs)
    finding.boxes = [Box(t_s=box_t, x=0.3, y=0.3, w=0.3, h=0.3)]
    return finding


def test_html_carries_a_screenshot_per_finding_and_examples_in_signed_boxes(tmp_path: Path) -> None:
    from release_me.shots import build_shots
    findings = [_with_boxes(f"F{i}", box_t=2.0 * i, clearance=ClearanceStatus.LIKELY_CLEARED) for i in range(5)]
    store, report = _setup(tmp_path, findings)
    report.frame_times = [0.0, 2.0, 4.0, 6.0, 8.0]
    store._jobs.save_report(report)
    for category in Category:
        store.sign_off(report, category, ALEX, confirm=True)
    state = store.state(report)
    shots = build_shots(report, state, _frames(tmp_path / "frames", 5))
    html = render_pdf_html(report, state, WHEN, shots)
    assert html.count('class="shot"') == 5 and "frame at 00:00:04, detection outlined" in html
    assert html.count("<figure>") == 3  # the logos box shows at most three examples
    assert "Screenshots are printed for" not in html  # nothing was left out


def test_html_says_when_screenshots_were_capped(tmp_path: Path) -> None:
    from release_me.shots import build_shots
    findings = [_with_boxes(f"F{i}", box_t=0.0) for i in range(3)]
    store, report = _setup(tmp_path, findings)
    report.frame_times = [0.0]
    store._jobs.save_report(report)
    state = store.state(report)
    shots = build_shots(report, state, _frames(tmp_path / "frames", 1), limit=2)
    assert "printed for 2 of the 3 findings that have a picture" in render_pdf_html(report, state, WHEN, shots)


def test_pdf_embeds_the_pictures(tmp_path: Path) -> None:
    findings = [_with_boxes("F1", box_t=0.0), _with_boxes("F2", box_t=2.0)]
    store, report = _setup(tmp_path, findings)
    report.frame_times = [0.0, 2.0]
    store._jobs.save_report(report)
    frames = _frames(tmp_path / "frames", 2)
    with_pics = render_pdf(report, store.state(report), WHEN, frames)
    without = render_pdf(report, store.state(report), WHEN, None)
    assert len(with_pics) > len(without) + 3000
    if shutil.which("pdfimages"):
        pdf_path = tmp_path / "p.pdf"
        pdf_path.write_bytes(with_pics)
        listing = subprocess.run(["pdfimages", "-list", str(pdf_path)], capture_output=True, text=True,
                                 check=True).stdout.strip().splitlines()
        assert len(listing) - 2 >= 2  # two header lines, then one row per embedded image


def test_pdf_fetcher_loads_embedded_pictures_but_nothing_external() -> None:
    from weasyprint import URLFetcher
    fetcher = URLFetcher(allowed_protocols={"data"})
    response = fetcher.fetch("data:image/png;base64,iVBORw0KGgo=")
    assert response.content_type == "image/png" and response.read(8) == b"\x89PNG\r\n\x1a\n"
    response.close()
    for url in ("http://127.0.0.1:9/x.png", "https://example.com/x.png", "file:///etc/passwd"):
        with pytest.raises(ValueError, match="disallowed protocol"):
            fetcher.fetch(url)
