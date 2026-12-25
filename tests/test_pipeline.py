from pathlib import Path

import pytest

from release_me.models import Claim, ClaimOrigin, ClearanceStatus, FindingType, ReleaseRecord, TranscriptSegment
from release_me.pipeline import MOCK_NOTICE, _fact_findings, run_pipeline
from release_me.pricing import plan_calls
from release_me.providers.mock import MOCK_SPOKEN_FACTS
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


def _flags(finding) -> set[str]:
    return {f.rule_id for f in finding.flags}


def test_pipeline_end_to_end(sample_video: Path, sample_releases: Path, tmp_path: Path) -> None:
    report = _run(sample_video, sample_releases, tmp_path)
    assert MOCK_NOTICE in report.notices
    types = {f.finding_type for f in report.findings}
    assert types == set(FindingType) - {FindingType.IDENTIFIER}  # OCR text is never a finding
    people = {f.label: f for f in report.findings if f.finding_type is FindingType.PERSON}
    assert people["Jane Smith"].clearance is ClearanceStatus.LIKELY_CLEARED   # face + age
    assert people["Tom Okafor"].clearance is ClearanceStatus.NEEDS_REVIEW     # caption only
    assert people["Priya Patel"].clearance is ClearanceStatus.UNCLEARED       # release unsigned
    assert people["Unidentified person 5"].clearance is ClearanceStatus.UNCLEARED
    assert people["Example Public Figure"].clearance is ClearanceStatus.NEEDS_REVIEW
    location = next(f for f in report.findings if f.finding_type is FindingType.LOCATION)
    assert location.clearance is ClearanceStatus.LIKELY_CLEARED  # matched location release R0004
    music = {f.attributes["category"]: f for f in report.findings if f.finding_type is FindingType.MUSIC}
    assert music["commercial"].clearance is ClearanceStatus.UNCLEARED
    assert {f.rule_id for f in music["commercial"].flags} == {"BRD-01", "BRD-09"}
    assert [r.release_id for r in report.unmatched_releases] == ["R0005"]


def test_child_rules_applied(sample_video: Path, sample_releases: Path, tmp_path: Path) -> None:
    report = _run(sample_video, sample_releases, tmp_path)
    people = {f.label: f for f in report.findings if f.finding_type is FindingType.PERSON}
    amy = people["Amy Jones"]
    # Parental release on file, but caption shows full name against a first-name-only release.
    assert amy.clearance is ClearanceStatus.UNCLEARED
    assert {"CHD-01", "CHD-02", "CHD-04", "CHD-05", "CHD-06", "CHD-08"} <= _flags(amy)
    assert "CHD-03" not in _flags(amy)  # parental consent present
    unknown = people["Unidentified person 7 (possible minor)"]  # age undetermined: fail-safe
    assert unknown.clearance is ClearanceStatus.UNCLEARED
    assert {"CHD-01", "CHD-03"} <= _flags(unknown)
    adults = [people[n] for n in ("Jane Smith", "Tom Okafor", "Priya Patel")]
    assert not any(f.rule_id.startswith("CHD") for p in adults for f in p.flags)
    assert any("skipped for 1 face(s)" in n for n in report.notices)  # only the unknown-age face


def test_brand_rules_applied(sample_video: Path, sample_releases: Path, tmp_path: Path) -> None:
    report = _run(sample_video, sample_releases, tmp_path)
    logo = next(f for f in report.findings if f.finding_type is FindingType.LOGO)
    assert {"BRD-01", "BRD-02", "BRD-04", "BRD-05"} <= _flags(logo)  # BRD-03/06: test_compliance
    assert logo.attributes["spoken_mentions"] == "1"
    html = render_html(report)
    assert "Rules cited in this report" in html and "15.4.1" in html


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
    assert "Processing cost" in render_html(report, show_cost=True)
    assert "Processing cost" not in (page := render_html(report)) and "total_usd" not in page  # not for customers


def test_tight_budget_trims_paid_stages(sample_video: Path, sample_releases: Path,
                                        tmp_path: Path) -> None:
    # Fixed costs for the 6 s clip: compute 0.05 h ($0.01785) + transcribe 6 s ($0.0006)
    # + claim extraction 3,020 input and 4,000 output tokens ($0.0460).
    report = _run(sample_video, sample_releases, tmp_path, budget=0.07)
    assert report.cost is not None and report.cost.trimmed
    # Fact verification is outside the budget (HSE-03); everything else is within it.
    assert report.cost.outside_budget_usd > 0
    assert report.cost.total_usd - report.cost.outside_budget_usd <= 0.07
    assert any("Budget cap" in n for n in report.notices)


def test_public_figure_lookup_needs_a_wholly_adult_estimate() -> None:
    from release_me.models import AgeBand, PersonCandidate, TimeRange
    from release_me.pipeline import _public_figure_candidates

    def person(tid, low, high):
        return PersonCandidate(track_id=tid, appearances=[TimeRange(start_s=0, end_s=1)],
                               age_band=AgeBand.ADULT, estimated_age_low=low,
                               estimated_age_high=high)

    chosen = _public_figure_candidates([person("a", 30, 40), person("b", 16, 26)])
    assert [p.track_id for p in chosen] == ["a"]  # HSE-01 / CHD-08


def test_rules_cited_include_parallels() -> None:
    from release_me.report import _rules_cited

    cited = {r["rule_id"] for r in _rules_cited({"CHD-03", "BRD-01"})}
    assert {"CHD-03", "OFC-7.4", "OFC-8.21", "BRD-01", "OFC-9.5"} <= cited


def test_incidental_adult_is_not_required_and_not_on_blur_list() -> None:
    from release_me.models import AgeBand, MediaInfo, PersonCandidate, Report, TimeRange
    from release_me.pipeline import build_findings
    from release_me.redaction import build_redaction_list

    bystander = PersonCandidate(track_id="t1", appearances=[TimeRange(start_s=3, end_s=4)],
                                age_band=AgeBand.ADULT, estimated_age_low=30,
                                estimated_age_high=45, max_frame_share=0.02)
    [finding] = build_findings([bystander], [], [], [])
    assert finding.clearance.value == "not_required"
    assert finding.label == "Incidental person 1"
    assert [f.rule_id for f in finding.flags] == ["HSE-02"]
    report = Report(job_id="j", title="t", provider_set="mock", findings=[finding],
                    media=MediaInfo(duration_s=10, fps=25, has_audio=False))
    assert build_redaction_list(report).rows == []


def test_mock_fact_checks_cover_each_outcome(sample_video, sample_releases, tmp_path) -> None:
    report = _run(sample_video, sample_releases, tmp_path)
    facts = {f.label: f for f in report.findings if f.finding_type.value == "fact"}
    status = {k: v.attributes["verification"] for k, v in facts.items()}
    assert status == {
        "The market has traded here since 1250.": "verified",
        "The town's hospital treats ten thousand patients a year.": "partially_verified",
        "Population: 52,000": "disputed",
    }
    assert facts["Population: 52,000"].attributes["origin"] == "on_screen"
    # The statistic caption is not treated as identifying information (CHD-05).
    child = next(f for f in report.findings if f.label == "Amy Jones")
    assert "Population" not in next(fl.message for fl in child.flags if fl.rule_id == "CHD-05")


def test_cost_counts_claims_checked_not_reserved(sample_video, sample_releases, tmp_path) -> None:
    report = _run(sample_video, sample_releases, tmp_path)
    searches = next(line for line in report.cost.lines if line.key == "web_search")
    assert searches.quantity == 3 * 3  # three mock claims, three searches each
    disputed = next(f for f in report.findings if f.label == "Population: 52,000")
    assert disputed.confidence == 0.0


def _fact_plan():
    return plan_calls(duration_s=60, unique_frames=0, face_clusters=0, source_gb=0,
                      budget_usd=6.0, has_audio=False, public_figures=False)


def test_every_claim_is_checked_however_many() -> None:
    providers = get_provider_set("mock")
    many = [TranscriptSegment(start_s=n, end_s=n + 1, text=" ".join(MOCK_SPOKEN_FACTS))
            for n in range(60)]
    plan = _fact_plan()
    findings = _fact_findings(providers, many, [], [], plan, [])
    assert len(findings) == plan.fact_claims == 120
    assert all(f.attributes["verification"] in {"verified", "partially_verified"}
               for f in findings)
    summary = plan.cost(6.0)
    assert next(line for line in summary.lines if line.key == "web_search").quantity == 360
    assert summary.outside_budget_usd > 6.0  # not limited by the budget


def test_a_contributors_name_never_reaches_the_search() -> None:
    providers = get_provider_set("mock")
    searched: list[str] = []
    verify = providers.facts.verify
    providers.facts.verify_all = None
    providers.facts.verify = lambda c, d, n: searched.append(c.text) or verify(c, d, n)
    providers.facts.extract_claims = lambda transcript, on_screen: [
        Claim(claim_id=f"C{n}", text=text, origin=ClaimOrigin.SPEECH, start_s=n, end_s=n + 1)
        for n, text in enumerate(["Corinne Slater is a member of the archery club.", "The bow is very old."])]
    releases = [ReleaseRecord(release_id="R1", full_name="Corinne Slater"),
                ReleaseRecord(release_id="R2", full_name="Very Old", release_type="location")]
    plan = _fact_plan()
    held, checked = _fact_findings(providers, [TranscriptSegment(start_s=0, end_s=1, text="x")], [], [], plan, releases)
    assert searched == ["The bow is very old."] and plan.fact_claims == 1
    assert held.attributes["not_searched"] == "Corinne Slater" and held.attributes["verification"] == "unverified"
    assert "not_searched" not in checked.attributes  # a place on a form is not a person


def test_no_speech_or_on_screen_text_skips_extraction() -> None:
    plan = _fact_plan()
    assert _fact_findings(get_provider_set("mock"), [], [], [], plan, []) == []
    lines = {line.key: line for line in plan.cost(6.0).lines}
    assert lines["gemini_input"].usd == lines["web_search"].usd == 0


def test_programme_without_facts_pays_for_extraction_only() -> None:
    plan = _fact_plan()
    transcript = [TranscriptSegment(start_s=0, end_s=5, text="Welcome back to the show.")]
    assert _fact_findings(get_provider_set("mock"), transcript, [], [], plan, []) == []
    lines = {line.key: line for line in plan.cost(6.0).lines}
    assert lines["web_search"].quantity == 0 and lines["gemini_input"].quantity > 0


def test_report_states_all_facts_checked(sample_video, sample_releases, tmp_path) -> None:
    report = _run(sample_video, sample_releases, tmp_path)
    assert any(n.startswith("All 3 fact(s) found were checked (HSE-03)") for n in report.notices)
    assert report.cost.outside_budget_usd == pytest.approx(3 * 0.087375, abs=1e-4)


# ---- coverage notices and length scaling

def test_full_coverage_gives_no_coverage_notice(sample_video: Path, sample_releases: Path, tmp_path: Path) -> None:
    report = _run(sample_video, sample_releases, tmp_path)
    assert not [n for n in report.notices if " covered " in n]


def test_a_stage_that_checks_fewer_shots_than_exist_says_so(
        sample_video: Path, sample_releases: Path, tmp_path: Path) -> None:
    from release_me.pricing import StageCaps
    report = run_pipeline(
        job_id="test", title="T", video=sample_video, work_dir=tmp_path,
        releases=parse_releases(sample_releases), providers=get_provider_set("mock"),
        scene_threshold=0.4, allow_public_figures=True, budget_usd=6.0,
        caps=StageCaps(logo_frames=1, music_requests=0),
    )
    shots = report.frames_unique
    assert shots >= 2
    assert f"Of {shots} distinct shots, the number examined was: logos 1 (spread evenly through the programme). " \
           "The rest were not analysed for these." in report.notices  # untouched stages stay quiet
    music = [n for n in report.notices if n.startswith("Music identification covered")]
    assert music == ["Music identification covered 0 of 1 ten-second windows (spread evenly through the "
                     "programme); the rest were not analysed."]


def test_a_three_hour_programme_gets_four_times_the_budget(
        sample_video: Path, sample_releases: Path, tmp_path: Path, monkeypatch) -> None:
    from release_me import media
    real_probe = media.probe
    monkeypatch.setattr(media, "probe", lambda path: real_probe(path).model_copy(update={"duration_s": 10_800.0}))
    report = _run(sample_video, sample_releases, tmp_path)
    assert report.cost.budget_usd == 24.0


def test_people_are_labelled_by_how_reliably_they_were_seen() -> None:
    from release_me.models import Frame, PersonCandidate, TimeRange
    from release_me.pipeline import build_findings

    def person(track: str, sightings: int, clear: int) -> PersonCandidate:
        return PersonCandidate(track_id=track, appearances=[TimeRange(start_s=0, end_s=1)],
                               sightings=sightings, clear_sightings=clear)

    frames = [Frame(index=0, timestamp_s=0.0, path="f.jpg")]
    findings = build_findings([person("a", 300, 280), person("b", 2, 0), PersonCandidate(
        track_id="c", appearances=[TimeRange(start_s=0, end_s=1)])], [], [], frames)
    a, b, c = (f.attributes for f in findings)
    assert (a["face_sightings"], a["identity_reliability"]) == ("300 (280 clear)", "solid")
    assert b["face_sightings"] == "2 (0 clear)" and b["identity_reliability"].startswith("brief appearance")
    assert "identity_reliability" not in c  # a provider that does not count sightings says nothing


def test_faces_glimpsed_for_a_moment_are_gathered_and_children_kept_apart() -> None:
    from release_me.models import AgeBand, Box, Frame, PersonCandidate, TimeRange
    from release_me.pipeline import build_findings

    def glimpse(track: str, t: float, band: AgeBand, name: str | None = None) -> PersonCandidate:
        return PersonCandidate(track_id=track, appearances=[TimeRange(start_s=t, end_s=t + 1)], sightings=1,
                               clear_sightings=0, age_band=band, max_frame_share=0.02, on_screen_name=name,
                               boxes=[Box(t_s=t, x=0.1, y=0.1, w=0.1, h=0.2)])

    child = AgeBand.UNDER_16
    people = [glimpse("a", 1, AgeBand.AGE_CHECK), glimpse("b", 5, AgeBand.AGE_CHECK), glimpse("c", 9, child),
              glimpse("d", 12, child), glimpse("e", 15, AgeBand.AGE_CHECK, name="Jo Bloggs")]
    findings = build_findings(people, [], [], [Frame(index=0, timestamp_s=0.0, path="f.jpg")])
    labels = [f.label for f in findings]
    assert labels[1:] == ["Possible children, seen briefly or unclearly (2 glimpses)",
                          "Faces seen briefly or unclearly (2 glimpses)"]  # the named one stays alone
    kids, others = findings[1:]
    assert kids.clearance is ClearanceStatus.UNCLEARED and {"HSE-01", "CHD-01", "CHD-03"} <= _flags(kids)
    assert not any(r.startswith("CHD") or r == "HSE-01" for r in _flags(others))
    assert len(kids.boxes) == len(kids.appearances) == 2  # every sighting is still there for the blur list


def test_the_channels_own_logo_is_not_flagged_but_others_are() -> None:
    from release_me.compliance import is_own_brand
    from release_me.models import DetectedItem, Frame, TimeRange
    from release_me.pipeline import build_findings
    items = [DetectedItem(label=n, finding_type=FindingType.LOGO, confidence=0.9,
                          appearances=[TimeRange(start_s=0, end_s=60)]) for n in ("BBC Radio 1", "Lanvin")]
    bbc, lanvin = build_findings([], items, [], [Frame(index=0, timestamp_s=0.0, path="f.jpg")], own_brands=["BBC"])
    assert bbc.clearance is ClearanceStatus.NOT_REQUIRED and not bbc.flags
    assert lanvin.clearance is ClearanceStatus.NEEDS_REVIEW and lanvin.flags
    assert not is_own_brand("BBCA Bank", ["BBC"]) and not is_own_brand("Nike", [""])
