"""End-to-end analysis pipeline: ingest -> extract -> analyse -> match -> report."""

from __future__ import annotations

import copy
import logging
import math
import re
import shutil
from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path

from . import media
from .camera_shots import count_shots, shot_starts
from .clock import MIN_LABELS, Word, differences, read_clock
from .compliance import (
    ProgrammeContext,
    age_check_flag,
    assess_minor,
    brand_prominence,
    flag,
    incidental_reason,
    is_brief_background,
    is_own_brand,
    is_possible_minor,
    sensitive_place_flag,
)
from .corroboration import NAME_JOIN, corroborate_locations, is_weak, suggestion
from .face_grouping import MIN_CLEAR_SIGHTINGS
from .keyframes import evenly_sample, unique_frames
from .lineup import LINEUP_MAX_S, Lineup, find_lineup
from .masking import mask_frames
from .matching import FACE_NAMES, LIKELY_THRESHOLD, name_similarity, rank_matches, rival
from .models import (
    AgeBand,
    Box,
    ClearanceStatus,
    ClockField,
    DetectedItem,
    Evidence,
    Finding,
    FindingType,
    Frame,
    MediaInfo,
    PersonCandidate,
    ReleaseRecord,
    Report,
    RuleFlag,
    Severity,
    ShowData,
    TimeRange,
    TranscriptSegment,
)
from .factcheck import REQUIRED_SOURCES, assess_claim, named_in, not_searched, search_domains
from .own_graphics import own_graphics_windows, remove_own_graphics
from .pricing import FRAME_STAGES, MUSIC_WINDOW_S, CallPlan, StageCaps, plan_calls, scale_factor
from .providers.base import ProviderSet
from .providers.google_api import GoogleApiError
from .rules import Thresholds
from .signs import read_names
from .trademarks import TRADEMARK_LABEL, merge_marks

WORDLESS_BRANDS_NOTICE = (
    "Brand badges and prints without a readable name, common on clothing, are NOT identified unless the logo "
    "service knows them. Check by eye what people are wearing.")
UNSEEN_BADGES_NOTICE = (
    "Badges without a known name are looked for on the clothing of the main people only, in a sample of their shots. "
    "Ones on objects, or on people seen only briefly, are NOT identified.")

log = logging.getLogger(__name__)

LABEL_MATCH_THRESHOLD = 0.85
FRAME_ROUNDING_S = 0.05  # a frame's time and the end of the black before it can differ in the last digits
MOCK_NOTICE = (
    "MOCK PROVIDERS: some or all findings in this report come from synthetic placeholder "
    "analysers. They are illustrative only and must not be relied on for clearance."
)
REVIEW_NOTICE = (
    "Automated findings are decision support only. Final clearance must be confirmed "
    "by a qualified clearance or legal reviewer."
)


def _nearest_frame(frames: list[Frame], t: float) -> int | None:
    if not frames:
        return None
    return min(frames, key=lambda f: abs(f.timestamp_s - t)).index


def _person_finding(
    idx: int,
    person: PersonCandidate,
    releases: list[ReleaseRecord],
    ctx: ProgrammeContext,
    thresholds: Thresholds,
) -> Finding:
    by_id = {r.release_id: r for r in releases}
    matches = rank_matches(person, releases)
    evidence: list[Evidence] = []
    if (second := rival(matches)) is not None:  # likely relatives: a person has to say which
        evidence.append(Evidence(kind="close_call", detail=(
            f"Looks like the photos of both {matches[0].full_name} ({matches[0].confidence:.0%}) and "
            f"{second.full_name} ({second.confidence:.0%}). Choose who this is.")))
        matches = []
    best = matches[0] if matches else None
    release = by_id[best.release_id] if best else None
    attributes: dict[str, str] = {"track_id": person.track_id, "age_band": person.age_band.value}
    if person.thumbnail_frame is not None:
        attributes["thumbnail_frame"] = str(person.thumbnail_frame)
    if person.estimated_age_low is not None:
        attributes["estimated_age"] = f"{person.estimated_age_low}-{person.estimated_age_high}"
    if person.max_frame_share is not None:
        attributes["max_frame_share"] = f"{person.max_frame_share:.0%}"
    if person.sightings:
        solid = person.clear_sightings >= MIN_CLEAR_SIGHTINGS
        attributes["face_sightings"] = f"{person.sightings} ({person.clear_sightings} clear)"
        attributes["identity_reliability"] = ("solid" if solid
                                              else "brief appearance: check this is one person")
    minor = is_possible_minor(person, release)
    incidental_flag = None

    if best is not None and release is not None:
        label, confidence = best.full_name, best.confidence
        if not release.signed:
            clearance = ClearanceStatus.UNCLEARED
            evidence.append(Evidence(kind="release_status", detail="Matched release is NOT signed"))
        elif best.confidence >= LIKELY_THRESHOLD:
            clearance = ClearanceStatus.LIKELY_CLEARED
        else:
            clearance = ClearanceStatus.NEEDS_REVIEW
    elif person.public_figure_name and not minor:
        label = person.public_figure_name
        confidence = person.public_figure_confidence or 0.0
        clearance = ClearanceStatus.NEEDS_REVIEW
        attributes["identified_as"] = "public figure"
        evidence.append(Evidence(kind="public_figure",
                                 detail="Recognised as a public figure; no release on file"))
    elif not minor and (reason := incidental_reason(person, ctx, thresholds)) is not None:
        label, confidence = f"Incidental person {idx}", 0.0
        clearance = ClearanceStatus.NOT_REQUIRED
        incidental_flag = flag("HSE-02", Severity.INFO, reason)
    else:
        background = (person.age_band is AgeBand.AGE_CHECK and person.clear_sightings < MIN_CLEAR_SIGHTINGS
                      and is_brief_background(person, thresholds))
        label = (f"Background face {idx}" if background
                 else f"Unidentified person {idx}" + (" (possible minor)" if minor else ""))
        confidence = 0.0
        clearance = ClearanceStatus.NEEDS_REVIEW if background else ClearanceStatus.UNCLEARED
        evidence.append(Evidence(kind="release_status", detail="No matching release found"))

    flags = [incidental_flag] if incidental_flag is not None else []
    if minor:
        clearance, flags = assess_minor(person, release, clearance, ctx)
    if (age_flag := age_check_flag(person, release)) is not None:
        flags.append(age_flag)
        if clearance is ClearanceStatus.LIKELY_CLEARED:
            clearance = ClearanceStatus.NEEDS_REVIEW
    has_consent = release is not None and release.signed and (not minor or bool(release.consent_by))
    if (place_flag := sensitive_place_flag(ctx, has_consent)) is not None:
        flags.append(place_flag)

    return Finding(
        finding_id=f"P{idx:03d}",
        finding_type=FindingType.PERSON,
        label=label,
        confidence=confidence,
        clearance=clearance,
        appearances=person.appearances,
        attributes=attributes,
        evidence=evidence,
        release_match=best,
        alternative_matches=matches[1:3],
        flags=flags,
        boxes=person.boxes,
    )


def _seen_briefly(person: PersonCandidate, finding: Finding, thresholds: Thresholds) -> bool:
    """Too few clear views to say who this is, and on screen only for a moment; or never seen clearly."""
    screen_s = sum(a.end_s - a.start_s for a in person.appearances)
    return (0 < person.sightings and person.clear_sightings < MIN_CLEAR_SIGHTINGS
            and finding.release_match is None and finding.clearance is not ClearanceStatus.NOT_REQUIRED
            and not (person.on_screen_name or person.spoken_name or person.public_figure_name)
            and (person.clear_sightings == 0 or screen_s <= thresholds.incidental_max_screen_s))


def _people_findings(people: list[PersonCandidate], releases: list[ReleaseRecord], ctx: ProgrammeContext,
                     thresholds: Thresholds) -> list[Finding]:
    """One finding per person, except that faces glimpsed or never clear are gathered into (at most) two:
    those who look like children, and everyone else. Every time and position is kept, so each one can
    still be stepped through, and is still on the blur list."""
    glimpsed: dict[bool, list[PersonCandidate]] = {True: [], False: []}
    for person in people:
        finding = _person_finding(0, person, releases, ctx, thresholds)
        if _seen_briefly(person, finding, thresholds):
            glimpsed[any(f.rule_id == "HSE-01" for f in finding.flags)].append(person)
    glimpsed = {child: group if len(group) > 1 else [] for child, group in glimpsed.items()}  # one is not a group
    gathered = {p.track_id for group in glimpsed.values() for p in group}
    main = [p for p in people if p.track_id not in gathered]
    findings = [_person_finding(i, p, releases, ctx, thresholds) for i, p in enumerate(main, start=1)]
    for child in (True, False):
        if glimpsed[child]:
            members = [_person_finding(0, p, releases, ctx, thresholds) for p in glimpsed[child]]
            findings.append(_glimpsed_finding(len(findings) + 1, glimpsed[child], members, child, thresholds))
    return findings


def _glimpsed_finding(idx: int, people: list[PersonCandidate], members: list[Finding], child: bool,
                      thresholds: Thresholds) -> Finding:
    n = len(people)
    large = sum((p.max_frame_share or 1.0) >= thresholds.incidental_max_frame_share for p in people)
    flags = list({f.rule_id: f for m in members for f in m.flags}.values())  # every rule any of them raised
    if child:
        label, clearance = f"Possible children, seen briefly or unclearly ({n} glimpses)", ClearanceStatus.UNCLEARED
        lead = flag("HSE-01", Severity.HIGH, f"{n} glimpses of faces that look young, too brief or unclear to say who "
                    "they are. Treated as children until someone has checked.")
    else:
        label, clearance = f"Faces seen briefly or unclearly ({n} glimpses)", ClearanceStatus.NEEDS_REVIEW
        lead = flag("HSE-04", Severity.WARN, f"{n} glimpses of faces, too brief or unclear to say who they are"
                    + (f", {large} of them large in the picture" if large else "")
                    + ". Most will be a contributor turning away. Check that none is a stranger who needs a "
                      "release, or under 18.")
    biggest = max(people, key=lambda p: p.max_frame_share or 0.0)
    attributes = {"grouped": str(n), "age_band": AgeBand.UNKNOWN.value if child else AgeBand.AGE_CHECK.value}
    if biggest.thumbnail_frame is not None:
        attributes["thumbnail_frame"] = str(biggest.thumbnail_frame)
    return Finding(
        finding_id=f"P{idx:03d}", finding_type=FindingType.PERSON, label=label, confidence=0.0, clearance=clearance,
        appearances=sorted((a for p in people for a in p.appearances), key=lambda a: a.start_s),
        attributes=attributes, flags=[lead, *(f for f in flags if f.rule_id != lead.rule_id)],
        boxes=sorted((b for p in people for b in p.boxes), key=lambda b: b.t_s))


def _item_clearance(item: DetectedItem, releases: list[ReleaseRecord]) -> tuple[ClearanceStatus, list[Evidence]]:
    wanted = {FindingType.LOCATION: "location", FindingType.MUSIC: "music",
              FindingType.ARTWORK: "material", FindingType.LOGO: "material"}[item.finding_type]
    names = item.label.split(NAME_JOIN) if item.finding_type is FindingType.LOCATION else [item.label]
    for r in releases:
        if r.release_type == wanted and any(
                name_similarity(r.full_name, name) >= LABEL_MATCH_THRESHOLD for name in names):
            status = ClearanceStatus.LIKELY_CLEARED if r.signed else ClearanceStatus.UNCLEARED
            return status, [Evidence(kind="release_document",
                                     detail=f"Matches {wanted} release {r.release_id} "
                                            f"({'signed' if r.signed else 'UNSIGNED'})")]
    if item.finding_type is FindingType.MUSIC and item.attributes.get("category") == "commercial":
        return ClearanceStatus.UNCLEARED, [Evidence(kind="rule",
                                                    detail="Commercial recording with no licence on file")]
    return ClearanceStatus.NEEDS_REVIEW, []


def _worn_by(item: DetectedItem, wearers: dict[str, str]) -> str:
    """An unnamed badge is called after the person wearing it, so the reviewer knows where to look."""
    wearer = wearers.get(item.attributes.get("wearer", ""))
    if wearer is None:
        return item.label
    return "Badge or logo worn by " + re.sub(r"^(Unidentified|Incidental|Background)", lambda m: m[0].lower(), wearer)


def build_findings(
    people: list[PersonCandidate],
    items: list[DetectedItem],
    releases: list[ReleaseRecord],
    frames: list[Frame],
    transcript: list[TranscriptSegment] | None = None,
    thresholds: Thresholds = Thresholds(),
    own_brands: Sequence[str] = (),
) -> list[Finding]:
    transcript = transcript or []
    reportable = [i for i in items if i.finding_type is not FindingType.IDENTIFIER]
    ctx = ProgrammeContext(
        identifiers=[i for i in items if i.finding_type is FindingType.IDENTIFIER],
        locations=[i for i in items if i.finding_type is FindingType.LOCATION and not is_weak(i)],
        archive=[i for i in items if i.finding_type is FindingType.ARTWORK
                 and i.attributes.get("material") == "archive"],
    )
    findings = _people_findings(people, releases, ctx, thresholds)
    wearers = {f.attributes["track_id"]: f.label for f in findings if "track_id" in f.attributes}
    starts = shot_starts(frames)
    prefix = {FindingType.LOGO: "L", FindingType.ARTWORK: "A",
              FindingType.LOCATION: "G", FindingType.MUSIC: "M"}
    counters: dict[FindingType, int] = {}
    for item in reportable:
        counters[item.finding_type] = counters.get(item.finding_type, 0) + 1
        clearance, extra = _item_clearance(item, releases)
        attributes = dict(item.attributes)
        flags: list[RuleFlag] = []
        if item.finding_type in (FindingType.LOGO, FindingType.ARTWORK):
            measures, flags = brand_prominence(item, transcript, thresholds, count_shots(item, starts))
            attributes.update(measures)
            if (attributes.get("brand_kind") == "sign" and clearance is ClearanceStatus.NEEDS_REVIEW
                    and int(measures["shots"]) < thresholds.recurrence_shots
                    and all(f.severity is Severity.INFO for f in flags)):
                clearance = ClearanceStatus.NOT_REQUIRED  # one shot of a shop front is fine
                extra = [Evidence(kind="rule", detail="Seen in one camera shot only, and not in close-up")]
            if item.finding_type is FindingType.LOGO and is_own_brand(
                    item.label.removeprefix(TRADEMARK_LABEL), own_brands):
                clearance, flags = ClearanceStatus.NOT_REQUIRED, []
                attributes["own_brand"] = "yes"
                extra = [Evidence(kind="rule", detail="Listed at upload as the channel's or producer's own brand")]
        elif item.finding_type is FindingType.MUSIC:
            flags = [flag("BRD-01", Severity.INFO,
                          "Check editorial justification for this musical reference (also Ofcom 9.5)."),
                     flag("BRD-09", Severity.INFO, "Musical tracks count as products.")]
        if item.finding_type is not FindingType.MUSIC and item.appearances:
            thumb = _nearest_frame(frames, item.appearances[0].start_s)
            if thumb is not None:
                attributes["thumbnail_frame"] = str(thumb)
        findings.append(Finding(
            finding_id=f"{prefix[item.finding_type]}{counters[item.finding_type]:03d}",
            finding_type=item.finding_type,
            label=suggestion(item) if item.finding_type is FindingType.LOCATION else _worn_by(item, wearers),
            confidence=item.confidence,
            clearance=clearance,
            appearances=item.appearances,
            attributes=attributes,
            evidence=item.evidence + extra,
            flags=flags,
            boxes=item.boxes,
        ))
    return findings


def _public_figure_candidates(people: list[PersonCandidate]) -> list[PersonCandidate]:
    """Adults worth a paid lookup: no strong release match, longest on screen first.

    Faces whose age is unknown are excluded too (fail-safe for CHD-08).
    """
    def screen_time(p: PersonCandidate) -> float:
        return sum(a.end_s - a.start_s for a in p.appearances)

    unmatched = [p for p in people
                 if p.age_band is AgeBand.ADULT  # CHD-08: never send a possible minor's face
                 and not is_possible_minor(p, None)  # HSE-01: estimate must be wholly adult
                 and max(p.reference_similarity.values(), default=0.0) < FACE_NAMES  # their release names them
                 and not p.on_screen_name and not p.spoken_name]
    return sorted(unmatched, key=screen_time, reverse=True)


def _fact_findings(
    providers: ProviderSet,
    transcript: list[TranscriptSegment],
    items: list[DetectedItem],
    frames: list[Frame],
    plan: CallPlan,
    releases: list[ReleaseRecord],
) -> list[Finding]:
    """HSE-03: extract every spoken and on-screen claim and verify each one.

    There is no cap, and verification is outside the budget guard, so its cost
    depends on how many facts the programme holds. The one exception is a claim
    that names a contributor: it is listed for the production to confirm and
    never searched. A programme with no speech and no on-screen text skips
    extraction. ``plan.fact_claims`` ends as the number of claims searched.
    """
    on_screen = [i for i in items if i.finding_type is FindingType.IDENTIFIER]
    if providers.facts is None or (not transcript and not on_screen):
        plan.skip_extraction()
        return []
    claims = providers.facts.extract_claims(transcript, on_screen)
    names = [r.full_name for r in releases if r.release_type == "contributor"]
    held = {c.claim_id: name for c in claims if (name := named_in(c.text, names))}
    searched = [c for c in claims if c.claim_id not in held]
    plan.fact_claims = len(searched)
    domains = search_domains()
    verify_all = getattr(providers.facts, "verify_all", None)  # several at a time, where supported
    checked = (verify_all(searched, domains, plan.searches_per_claim) if verify_all
               else [providers.facts.verify(c, domains, plan.searches_per_claim) for c in searched])
    found = {c.claim_id: sources for c, sources in zip(searched, checked, strict=True)}
    usage = getattr(providers.facts, "usage", None)
    if usage is not None:
        plan.measured_facts = (usage.input_tokens, usage.output_tokens, usage.searches)
    findings: list[Finding] = []
    for n, claim in enumerate(claims, start=1):
        name = held.get(claim.claim_id)
        result = not_searched(claim, name) if name else assess_claim(claim, found[claim.claim_id] or [])
        findings.append(Finding(
            finding_id=f"F{n:03d}",
            finding_type=FindingType.FACT,
            label=claim.text,
            # Share of the required independent sources found; nil once contradicted.
            confidence=0.0 if result.contradicting
            else min(1.0, len(result.supporting) / REQUIRED_SOURCES),
            clearance=result.clearance,
            appearances=[TimeRange(start_s=claim.start_s, end_s=claim.end_s)],
            attributes={
                "origin": claim.origin.value,
                "verification": result.status.value,
                "sources_supporting": str(len(result.supporting)),
                "supported_by": ", ".join(result.supporting) or "none",
                "contradicted_by": ", ".join(result.contradicting) or "none",
                **({"not_searched": name} if name else {}),
                **({"disputed_outside_list": ", ".join(result.outside_against)} if result.outside_against else {}),
                **({"no_trusted_source": "yes"} if result.no_trusted_source else {}),
                **({"thumbnail_frame": str(f)}
                   if (f := _nearest_frame(frames, claim.start_s)) is not None else {}),
            },
            evidence=result.evidence,
            flags=result.flags,
        ))
    return findings


def _artwork_frames(items: list[DetectedItem], keyframes: list[Frame]) -> list[Frame]:
    """The analysed frame nearest to where each artwork match starts, so its on-screen text is read too
    (a title card is how a match on the programme's own graphics is recognised)."""
    chosen: dict[int, Frame] = {}
    for item in items:
        # Only whole-frame matches can be a title card; a picture on a wall (``seen_in_frames``) cannot.
        if item.finding_type is FindingType.ARTWORK and keyframes and "seen_in_frames" not in item.attributes:
            for appearance in item.appearances:
                frame = min(keyframes, key=lambda f: abs(f.timestamp_s - appearance.start_s))
                chosen[frame.index] = frame
    return sorted(chosen.values(), key=lambda f: f.timestamp_s)


def _read_opening(lineup: Lineup, people: list[PersonCandidate], unsure: list[Box], mask_dir: Path,
                  read_words: Callable[[bytes], tuple[list[Word], float]] | None) -> tuple[ShowData, int]:
    """Decide whether the still picture before the programme is a clock, and read it. Returns the number of
    pictures read too, for the cost. See ``lineup`` for why the default answer is no."""
    before = ShowData(bars=lineup.bars, programme_start_s=lineup.start_without_clock_s)
    clock, frame = lineup.clock, lineup.clock_frame
    if clock is None or frame is None:
        return before, 0
    somebody = any(clock.start_s <= b.t_s <= clock.end_s for b in [*(b for p in people for b in p.boxes), *unsure])
    in_its_place = lineup.bars is not None and lineup.black_after_clock and not somebody
    fields: list[ClockField] = []
    other: list[str] = []
    unread, read = None, 0
    if read_words is None:
        unread = "No text-reading service is connected."
    else:
        try:
            [masked] = mask_frames([frame], people, mask_dir, unsure).frames  # CHD-08, as for every other stage
            words, aspect = read_words(Path(masked.path).read_bytes())
            fields, other = read_clock(words, aspect)
            read = 1
        except (GoogleApiError, OSError) as exc:
            unread = f"The clock could not be read ({exc})."
        finally:
            shutil.rmtree(mask_dir, ignore_errors=True)
    if len(fields) >= MIN_LABELS or (in_its_place and (fields or other or unread)):
        return ShowData(bars=lineup.bars, clock=clock, clock_frame=frame.index, fields=fields, other_text=other,
                        programme_start_s=lineup.start_after_clock_s, unread=unread), read
    return before, read


def _coverage_notices(plan: CallPlan, shots: int, faces: int, info: MediaInfo, *,
                      connected: frozenset[str] = FRAME_STAGES, public_figures: bool = True,
                      music: bool = True) -> list[str]:
    """Say so whenever a paid stage looked at fewer items than the programme has, whether the cap
    or the budget caused it. Coverage that is silently partial would read as an all-clear. Stages that
    are not connected at all are left out: another notice already says they were not done."""
    notices = []
    partial = [(label, checked) for label, checked, key in (
        ("logos", plan.logo_frames, "vision_logo"), ("locations", plan.landmark_frames, "vision_landmark"),
        ("published images", plan.web_frames, "vision_web"), ("pictures and posters", plan.object_frames,
                                                             "vision_object"),
        ("on-screen text", plan.text_frames, "vision_text")) if key in connected and checked < shots]
    if partial:
        notices.append(f"Of {shots} distinct shots, the number examined was: "
                       + ", ".join(f"{label} {checked}" for label, checked in partial)
                       + " (spread evenly through the programme). The rest were not analysed for these.")
    windows = math.ceil(info.duration_s / MUSIC_WINDOW_S) if info.has_audio else 0
    if public_figures and plan.celebrity_faces < faces:
        notices.append(f"Public-figure lookup covered {plan.celebrity_faces} of {faces} faces (longest on screen "
                       "first); the rest were not analysed.")
    if music and plan.music_requests < windows:
        notices.append(f"Music identification covered {plan.music_requests} of {windows} ten-second windows (spread "
                       "evenly through the programme); the rest were not analysed.")
    return notices


def run_pipeline(
    *,
    job_id: str,
    title: str,
    video: Path,
    work_dir: Path,
    releases: list[ReleaseRecord],
    providers: ProviderSet,
    scene_threshold: float,
    allow_public_figures: bool,
    budget_usd: float,
    caps: StageCaps = StageCaps(),
    thresholds: Thresholds = Thresholds(),
    series: str | None = None,
    transmission_date: date | None = None,
    own_brands: Sequence[str] = (),
    check_facts: bool = True,
) -> Report:
    if not check_facts:  # not bought: nothing is sent to the fact checker and nothing is spent on it
        providers = copy.copy(providers)
        providers.facts = None
    log.info("job %s: probing", job_id)
    info = media.probe(video)
    # ``budget_usd`` and ``caps`` are for a 45-minute programme; a longer one gets proportionally more.
    factor = scale_factor(info.duration_s)
    caps = caps.scaled(factor)
    budget_usd = round(budget_usd * factor, 2)
    source_gb = video.stat().st_size / 1024**3
    log.info("job %s: extracting frames", job_id)
    frames = media.extract_frames(video, work_dir / "frames", scene_threshold=scene_threshold)
    audio = media.extract_audio(video, work_dir / "audio.wav") if info.has_audio else None
    # Bars, clock and black are not programme: nothing before the programme's first frame is analysed.
    all_frames = frames
    lineup = find_lineup(frames, media.black_spans(video, LINEUP_MAX_S)) if find_lineup(frames, None) else None
    if lineup is not None and lineup.start_without_clock_s > 0:
        frames = [f for f in frames if f.timestamp_s >= lineup.start_without_clock_s - FRAME_ROUNDING_S]
    # Free, local stage: detect and cluster every face in every sampled frame.
    people = providers.faces.analyse(frames, releases)
    unsure_faces: list[Box] = getattr(providers.faces, "unsure_faces", [])
    show, clock_readings = (_read_opening(lineup, people, unsure_faces, work_dir / "clock", providers.read_words)
                            if lineup is not None else (ShowData(), 0))
    show.differences = differences(show, title, series, info.duration_s)
    if show.clock is not None:
        begins = show.programme_start_s - FRAME_ROUNDING_S
        frames = [f for f in frames if f.timestamp_s >= begins]
        people = [p for p in people if any(b.t_s >= begins for b in p.boxes) or not p.boxes]  # a face on the clock
    keyframes = unique_frames(frames)
    log.info("job %s: %d frames sampled, %d unique", job_id, len(all_frames), len(keyframes))
    lookup = _public_figure_candidates(people)

    plan = plan_calls(
        duration_s=info.duration_s, unique_frames=len(keyframes), face_clusters=len(lookup),
        source_gb=source_gb, budget_usd=budget_usd, caps=caps,
        has_audio=info.has_audio, public_figures=allow_public_figures,
        fact_checking=providers.facts is not None, music=bool(providers.audio),
        connected=frozenset(vp.price_key for vp in providers.visual),
    )
    allowance = {"vision_logo": plan.logo_frames, "vision_landmark": plan.landmark_frames,
                 "vision_web": plan.web_frames, "vision_object": plan.object_frames,
                 "vision_text": plan.text_frames}

    # Paid stages, each limited to the planner's allowance.
    providers.faces.lookup_public_figures(lookup, plan.celebrity_faces)
    if providers.sight:
        providers.sight.begin_scan()
    items: list[DetectedItem] = []
    provider_notices: list[str] = [*providers.notices, *getattr(providers.faces, "notices", [])]
    extra_units: dict[str, int] = {}
    mask_dir = work_dir / "masked"
    masked_frames: set[int] = set()
    searched_covered: set[int] = set()  # pictures searched for online copies with faces blacked out
    try:
        for vp in providers.visual:
            limit = allowance[vp.price_key]
            sample = evenly_sample(keyframes, limit)
            if vp.price_key == "vision_text" and limit:
                extra = _artwork_frames(items, keyframes)[:limit]
                even = evenly_sample(keyframes, limit - len(extra))  # same number of frames, nothing extra to pay
                sample = sorted({f.index: f for f in [*even, *extra]}.values(), key=lambda f: f.timestamp_s)
            if getattr(vp, "searches_online", False):
                # A search for copies online is a search with whatever the picture shows: no face goes to it.
                searched = mask_frames(sample, people, mask_dir / "every_face", unsure_faces,
                                       everyone=True, find=providers.find_faces)
                sample, searched_covered = searched.frames, set(searched.masked_indices)
            elif getattr(vp, "sends_images", False):
                # CHD-08: nothing that might show a child's face leaves our servers.
                masked = mask_frames(sample, people, mask_dir, unsure_faces)
                sample, masked_frames = masked.frames, masked_frames | masked.masked_indices
            if hasattr(vp, "title"):
                vp.title = title
            if hasattr(vp, "max_lookups"):
                vp.max_lookups = plan.picture_lookups
            items.extend(vp.analyse(sample))
            for key, used in getattr(vp, "extra_units", {}).items():
                extra_units[key] = extra_units.get(key, 0) + used
            provider_notices.extend(getattr(vp, "notices", []))
    finally:
        shutil.rmtree(mask_dir, ignore_errors=True)  # masked copies exist only for the job
    plan.picture_lookups = extra_units.get("vision_web", 0)
    if providers.sight:
        plan.measured_pictures = (providers.sight.usage.input_tokens, providers.sight.usage.output_tokens)
    plan.logo_readings = extra_units.get("vision_text", 0) + clock_readings
    for ap in providers.audio:
        items.extend(ap.analyse(audio, info.duration_s, plan.music_requests))
        provider_notices.extend(getattr(ap, "notices", []))  # e.g. "music was NOT checked"
    transcript = providers.speech.transcribe(audio, info.duration_s)
    provider_notices.extend(getattr(providers.speech, "notices", []))
    if any(vp.price_key == "vision_logo" and getattr(vp, "sends_images", False) for vp in providers.visual):
        provider_notices.append(WORDLESS_BRANDS_NOTICE if providers.badges is None else UNSEEN_BADGES_NOTICE)
    if not providers.audio:
        provider_notices.append("Music was NOT identified: no music recognition service is connected.")
    if providers.facts is None:
        why = "no fact-checking service is connected" if check_facts else "fact checking was not ordered for this scan"
        provider_notices.append(f"Facts stated in the programme were NOT checked: {why} (HSE-03).")
    ocr_items = [i for i in items if i.finding_type is FindingType.IDENTIFIER]
    items, own_notices = remove_own_graphics(items, own_graphics_windows(title, ocr_items), title)
    items = corroborate_locations(items, transcript, ocr_items)
    provider_notices.extend(own_notices)
    items = merge_marks(items)
    logos = [i for i in items if i.finding_type is FindingType.LOGO]
    signs, seen_once = read_names(
        ocr_items, shot_starts(frames), thresholds.recurrence_shots, title=title, own_brands=own_brands,
        known=[text for i in logos for text in (i.label, i.attributes.get("lettering", ""))],
        brands=[i for i in logos if "brand_kind" not in i.attributes])
    items += signs
    if providers.logo_search is not None:
        # Named brands only, after their names were counted. The frames stay on our server, so none is covered.
        providers.logo_search.analyse([i for i in logos if "brand_kind" not in i.attributes
                                       and not is_own_brand(i.label, own_brands)], frames)
    if providers.badges is not None:
        def cover(chosen: list[Frame]) -> list[Frame]:
            nonlocal masked_frames
            masked = mask_frames(chosen, people, mask_dir, unsure_faces)
            masked_frames = masked_frames | masked.masked_indices
            return masked.frames

        named = [i for i in items if i.finding_type is FindingType.LOGO]
        try:
            items += providers.badges.analyse(
                frames, people, caps.badge_looks, cover, named=named,
                known=[*own_brands, *(text for i in named for text in (
                    i.label, i.attributes.get("lettering", ""), i.attributes.get("wording", "")))])
        finally:
            shutil.rmtree(mask_dir, ignore_errors=True)
        plan.logo_readings += providers.badges.readings
    items += seen_once  # after the badges, which need only the names that count
    if searched_covered:
        provider_notices.append(f"Every face found was blacked out in {len(searched_covered)} picture(s) before they "
                                "were searched for copies online, so a published photograph of a person may not be "
                                "recognised.")
    if masked_frames:
        provider_notices.append(
            f"Faces of people not confirmed as adult, and anything that might be a face, were blacked out in "
            f"{len(masked_frames)} frame(s) before they were sent to a third party (CHD-08). A face our detector "
            "gave no sign of would not have been covered.")
    if providers.animals is not None:  # after every stage that covers faces: an animal's stays covered
        people, animal_notices = providers.animals.split(frames, people)
        provider_notices.extend(animal_notices)
    findings = build_findings(people, items, releases, frames, transcript, thresholds, own_brands)
    if providers.facts is not None and hasattr(providers.facts, "title"):
        providers.facts.title = title  # context for resolving "here" and "the show"
    findings += _fact_findings(providers, transcript, ocr_items, frames, plan, releases)
    fact_notices = getattr(providers.facts, "notices", [])
    provider_notices.extend(fact_notices)
    matched = {f.release_match.release_id for f in findings if f.release_match}
    cost = plan.cost(budget_usd)
    notices = [REVIEW_NOTICE, *provider_notices]
    if providers.name in {"mock", "local"}:
        notices.insert(0, MOCK_NOTICE)
    # Faces that would otherwise have been looked up, held back only for age (CHD-08).
    skipped = sum(1 for p in people
                  if (p.age_band is not AgeBand.ADULT or is_possible_minor(p, None))
                  and max(p.reference_similarity.values(), default=0.0) < FACE_NAMES
                  and not p.on_screen_name and not p.spoken_name)
    if allow_public_figures and skipped:
        notices.append(f"Public-figure lookup skipped for {skipped} face(s) not confirmed as adult "
                       "(CHD-08: possible minors are never sent to third parties).")
    notices.extend(_coverage_notices(
        plan, len(keyframes), len(lookup), info, music=bool(providers.audio), public_figures=allow_public_figures,
        connected=frozenset(vp.price_key for vp in providers.visual)))
    if cost.trimmed:
        dropped = ", ".join(f"{k.replace('_', ' ')}: {v}" for k, v in cost.trimmed.items())
        notices.append(f"Budget cap ${budget_usd:.2f} reached; reduced coverage ({dropped}).")
    held_facts = sum(1 for f in findings if "not_searched" in f.attributes)
    if held_facts:
        notices.append(f"{held_facts} fact(s) name a contributor and were not searched online; the production "
                       "should confirm them.")
    if plan.fact_claims and not any("could not be checked (" in n for n in fact_notices):
        others = " other" if held_facts else ""
        notices.append(f"All {plan.fact_claims}{others} fact(s) found were checked (HSE-03). Fact checks "
                       f"are not limited by the budget cap: ${cost.outside_budget_usd:.2f}.")
    return Report(
        job_id=job_id,
        title=title,
        media=info,
        provider_set=providers.name,
        findings=findings,
        unmatched_releases=[r for r in releases
                            if r.release_type == "contributor" and r.release_id not in matched],
        notices=notices,
        frames_sampled=len(all_frames),
        frames_unique=len(keyframes),
        cost=cost,
        series=series,
        transmission_date=transmission_date,
        transcript=transcript,
        frame_times=[f.timestamp_s for f in all_frames],
        show_data=show,
    )
