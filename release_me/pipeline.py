"""End-to-end analysis pipeline: ingest -> extract -> analyse -> match -> report."""

from __future__ import annotations

import logging
from pathlib import Path

from . import media
from .matching import LIKELY_THRESHOLD, name_similarity, rank_matches
from .models import (
    ClearanceStatus,
    DetectedItem,
    Evidence,
    Finding,
    FindingType,
    Frame,
    PersonCandidate,
    ReleaseRecord,
    Report,
)
from .providers.base import ProviderSet

log = logging.getLogger(__name__)

LABEL_MATCH_THRESHOLD = 0.85
MOCK_NOTICE = (
    "MOCK PROVIDERS: this report was generated with synthetic placeholder analysers. "
    "Findings are illustrative only and must not be relied on for clearance."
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
    idx: int, person: PersonCandidate, releases: list[ReleaseRecord]
) -> Finding:
    by_id = {r.release_id: r for r in releases}
    matches = rank_matches(person, releases)
    best = matches[0] if matches else None
    evidence: list[Evidence] = []
    attributes: dict[str, str] = {"track_id": person.track_id}
    if person.thumbnail_frame is not None:
        attributes["thumbnail_frame"] = str(person.thumbnail_frame)
    if person.estimated_age_low is not None:
        attributes["estimated_age"] = f"{person.estimated_age_low}-{person.estimated_age_high}"

    if best is not None:
        release = by_id[best.release_id]
        label, confidence = best.full_name, best.confidence
        if not release.signed:
            clearance = ClearanceStatus.UNCLEARED
            evidence.append(Evidence(kind="release_status", detail="Matched release is NOT signed"))
        elif best.confidence >= LIKELY_THRESHOLD:
            clearance = ClearanceStatus.LIKELY_CLEARED
        else:
            clearance = ClearanceStatus.NEEDS_REVIEW
    elif person.public_figure_name:
        label = person.public_figure_name
        confidence = person.public_figure_confidence or 0.0
        clearance = ClearanceStatus.NEEDS_REVIEW
        attributes["identified_as"] = "public figure"
        evidence.append(Evidence(kind="public_figure",
                                 detail="Recognised as a public figure; no release on file"))
    else:
        label = f"Unidentified person {idx}"
        confidence = 0.0
        clearance = ClearanceStatus.UNCLEARED
        evidence.append(Evidence(kind="release_status", detail="No matching release found"))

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
    )


def _item_clearance(item: DetectedItem, releases: list[ReleaseRecord]) -> tuple[ClearanceStatus, list[Evidence]]:
    wanted = {FindingType.LOCATION: "location", FindingType.MUSIC: "music",
              FindingType.ARTWORK: "material", FindingType.LOGO: "material"}[item.finding_type]
    for r in releases:
        if r.release_type == wanted and name_similarity(r.full_name, item.label) >= LABEL_MATCH_THRESHOLD:
            status = ClearanceStatus.LIKELY_CLEARED if r.signed else ClearanceStatus.UNCLEARED
            return status, [Evidence(kind="release_document",
                                     detail=f"Matches {wanted} release {r.release_id} "
                                            f"({'signed' if r.signed else 'UNSIGNED'})")]
    if item.finding_type is FindingType.MUSIC and item.attributes.get("category") == "commercial":
        return ClearanceStatus.UNCLEARED, [Evidence(kind="rule",
                                                    detail="Commercial recording with no licence on file")]
    return ClearanceStatus.NEEDS_REVIEW, []


def build_findings(
    people: list[PersonCandidate],
    items: list[DetectedItem],
    releases: list[ReleaseRecord],
    frames: list[Frame],
) -> list[Finding]:
    findings = [_person_finding(i + 1, p, releases) for i, p in enumerate(people)]
    prefix = {FindingType.LOGO: "L", FindingType.ARTWORK: "A",
              FindingType.LOCATION: "G", FindingType.MUSIC: "M"}
    counters: dict[FindingType, int] = {}
    for item in items:
        counters[item.finding_type] = counters.get(item.finding_type, 0) + 1
        clearance, extra = _item_clearance(item, releases)
        attributes = dict(item.attributes)
        if item.finding_type is not FindingType.MUSIC and item.appearances:
            thumb = _nearest_frame(frames, item.appearances[0].start_s)
            if thumb is not None:
                attributes["thumbnail_frame"] = str(thumb)
        findings.append(Finding(
            finding_id=f"{prefix[item.finding_type]}{counters[item.finding_type]:03d}",
            finding_type=item.finding_type,
            label=item.label,
            confidence=item.confidence,
            clearance=clearance,
            appearances=item.appearances,
            attributes=attributes,
            evidence=item.evidence + extra,
        ))
    return findings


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
) -> Report:
    log.info("job %s: probing", job_id)
    info = media.probe(video)
    log.info("job %s: extracting frames", job_id)
    frames = media.extract_frames(video, work_dir / "frames", scene_threshold=scene_threshold)
    audio = media.extract_audio(video, work_dir / "audio.wav") if info.has_audio else None

    log.info("job %s: analysing %d frames", job_id, len(frames))
    people = providers.faces.analyse(frames, releases, allow_public_figures)
    items: list[DetectedItem] = []
    for vp in providers.visual:
        items.extend(vp.analyse(frames))
    for ap in providers.audio:
        items.extend(ap.analyse(audio, info.duration_s))

    findings = build_findings(people, items, releases, frames)
    matched = {f.release_match.release_id for f in findings if f.release_match}
    notices = [REVIEW_NOTICE]
    if providers.name == "mock":
        notices.insert(0, MOCK_NOTICE)
    return Report(
        job_id=job_id,
        title=title,
        media=info,
        provider_set=providers.name,
        findings=findings,
        unmatched_releases=[r for r in releases
                            if r.release_type == "contributor" and r.release_id not in matched],
        notices=notices,
    )
