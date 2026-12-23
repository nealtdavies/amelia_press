"""Turn detections into rule flags (see rules.py and docs/COMPLIANCE_RULES.md).

The tool measures and flags; it never decides editorial justification.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field

from .age import LOOKS_YOUNG_MIN_UNDER_20
from .corroboration import scored_names
from .face_grouping import MIN_CLEAR_SIGHTINGS
from .models import (
    AgeBand,
    ClearanceStatus,
    DetectedItem,
    FindingType,
    IdentificationLevel,
    PersonCandidate,
    ReleaseRecord,
    RuleFlag,
    Severity,
    TimeRange,
    TranscriptSegment,
)
from .rules import CHILD_AGE_LIMIT, RULES, Thresholds

# OCR identifier categories -> BBC 9.4.20 identifying-feature categories.
_IDENTIFIER_CATEGORY = {"school": "school", "street_sign": "location",
                        "number_plate": "location", "house_number": "location"}


def flag(rule_id: str, severity: Severity, message: str) -> RuleFlag:
    if rule_id not in RULES:
        raise KeyError(f"Unknown rule id {rule_id}")
    return RuleFlag(rule_id=rule_id, severity=severity, message=message)


def _tc(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def normalise_label(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().casefold()
    return re.sub(r"[^a-z0-9]+", " ", folded).strip()


def find_mentions(label: str, transcript: list[TranscriptSegment]) -> list[TranscriptSegment]:
    """Transcript segments that say ``label`` as a whole phrase (case/accents ignored)."""
    phrase = normalise_label(label)
    if not phrase:
        return []
    pattern = re.compile(rf"\b{re.escape(phrase)}\b")
    return [seg for seg in transcript if pattern.search(normalise_label(seg.text))]


def _overlaps(a: TimeRange | TranscriptSegment, b: TimeRange, slack: float = 0.0) -> bool:
    return a.start_s <= b.end_s + slack and b.start_s <= a.end_s + slack


# ------------------------------------------------------------------ brands


def brand_prominence(
    item: DetectedItem, transcript: list[TranscriptSegment], th: Thresholds, shots: int
) -> tuple[dict[str, str], list[RuleFlag]]:
    """Prominence measures and flags for a logo or artwork (s15 15.2.3, 15.4.1, 15.4.9).

    ``shots`` is the number of different camera shots it was seen in (``camera_shots.count_shots``).
    """
    durations = [a.end_s - a.start_s for a in item.appearances]
    mentions = find_mentions(item.label, transcript)
    attributes = {
        "appearances": str(len(item.appearances)),
        "shots": str(shots),
        "screen_time_s": f"{sum(durations):.1f}",
        "longest_s": f"{max(durations, default=0.0):.1f}",
        "spoken_mentions": str(len(mentions)),
    }
    if item.max_frame_share is not None:
        attributes["max_frame_share"] = f"{item.max_frame_share:.0%}"

    flags = [flag("BRD-01", Severity.INFO,
                  "Check editorial justification for this reference (also Ofcom 9.5).")]
    if item.attributes.get("brand_kind") == "unidentified":
        flags.append(flag("HSE-08", Severity.WARN, "Nothing could put a name to this. Identify it, then cover it or "
                          "clear it."))
        return attributes, flags  # seen in samples only, so how prominent it is cannot be judged
    if "grouped" in item.attributes:
        return attributes, flags  # several different marks in one finding: their totals mean nothing together
    artwork = item.finding_type is FindingType.ARTWORK
    if artwork:
        flags.append(flag("BRD-09", Severity.INFO, "Artistic works count as products."))
    elif item.attributes.get("brand_kind") == "trademark":
        flags.append(flag("HSE-07", Severity.WARN, "Trade mark image: cover it or clear it, even in one shot."))
    elif item.attributes.get("brand_kind") != "sign":
        flags.append(flag("HSE-06", Severity.WARN, "Well-known brand: cover it or clear it, even in one shot."))
    if item.max_frame_share is not None and item.max_frame_share >= th.closeup_frame_share:
        flags.append(flag("BRD-02", Severity.WARN,
                          f"Close-up: fills up to {item.max_frame_share:.0%} of frame."))
    if durations and max(durations) >= th.linger_s:
        flags.append(flag("BRD-03", Severity.WARN,
                          f"Held on screen for {max(durations):.1f} s continuously."))
    if shots >= (th.recurrence_shots_artwork if artwork else th.recurrence_shots):
        flags.append(flag("BRD-06", Severity.WARN,
                          f"Seen in {shots} different camera shots: possible undue prominence."))
    if mentions:
        flags.append(flag("BRD-04", Severity.WARN,
                          f"Spoken {len(mentions)}x: " + ", ".join(_tc(m.start_s) for m in mentions)))
        both = [m for m in mentions
                if any(_overlaps(m, a, th.mention_overlap_s) for a in item.appearances)]
        if both:
            flags.append(flag("BRD-05", Severity.HIGH,
                              "Mentioned while on screen at " + ", ".join(_tc(m.start_s) for m in both)
                              + " (verbal + visual: greater risk)."))
    return attributes, flags


def is_own_brand(label: str, own_brands: Sequence[str]) -> bool:
    """Is this the channel's or production company's own brand? "BBC" covers "BBC Radio 1", not "BBCA"."""
    words = re.findall(r"[a-z0-9]+", label.casefold())
    for brand in own_brands:
        own = re.findall(r"[a-z0-9]+", brand.casefold())
        if own and words[:len(own)] == own:
            return True
    return False


# ------------------------------------------------------------------ children


@dataclass
class ProgrammeContext:
    """Programme-wide detections needed for child checks (jigsaw spans the whole show)."""

    identifiers: list[DetectedItem] = field(default_factory=list)
    locations: list[DetectedItem] = field(default_factory=list)
    archive: list[DetectedItem] = field(default_factory=list)

    def sensitive_places(self) -> list[DetectedItem]:
        """Places of the kinds Ofcom 8.8 names, from on-screen text and place detection."""
        return [i for i in self.identifiers + self.locations
                if i.attributes.get("identifying") == "school" or _SENSITIVE_PLACE.search(i.label)]


# Ofcom 8.8: "ambulances, hospitals, schools, prisons or police stations".
_SENSITIVE_PLACE = re.compile(r"\b(ambulance|hospital|school|prison|police station)s?\b", re.I)


def incidental_reason(person: PersonCandidate, ctx: ProgrammeContext, th: Thresholds) -> str | None:
    """HSE-02: why an unidentified adult counts as incidental, or ``None``.

    Every condition must hold, and missing data counts against: not a possible
    minor, not named or recognised, a measured face size under the limit, brief
    screen time, and no sensitive place in the programme (Ofcom 8.8 then asks for
    consent from those in sensitive situations).
    """
    if person.age_band is not AgeBand.ADULT or is_possible_minor(person, None):
        return None
    if person.max_frame_share is None or not is_brief_background(person, th) or ctx.sensitive_places():
        return None
    screen_s = sum(a.end_s - a.start_s for a in person.appearances)
    return (f"Unnamed adult, face at most {person.max_frame_share:.0%} of frame, "
            f"{screen_s:.0f} s on screen: incidental, consent not normally required.")


def sensitive_place_flag(ctx: ProgrammeContext, has_consent: bool) -> RuleFlag | None:
    """OFC-8.8: a person without consent in a programme that shows a sensitive place.

    Place and person are matched across the whole programme, not shot by shot,
    because sampled frames cannot show reliably that a person was inside the place.
    """
    places = ctx.sensitive_places()
    if has_consent or not places:
        return None
    where = "; ".join(f"{scored_names(p)} at {_tc(p.appearances[0].start_s) if p.appearances else '?'}"
                      for p in places)
    return flag("OFC-8.8", Severity.WARN,
                f"Possible sensitive place in programme: {where}. Confirm it. Separate consent is normally needed "
                "unless the person will not be identifiable.")


def appears_clearly_young(person: PersonCandidate) -> bool:
    """HSE-01: the face alone says under 18 (whole estimated range below the limit)."""
    if person.age_band in (AgeBand.UNDER_16, AgeBand.AGE_16_17):
        return True
    return person.estimated_age_high is not None and person.estimated_age_high < CHILD_AGE_LIMIT


def _release_states_adult(release: ReleaseRecord | None) -> bool:
    return (release is not None and not release.is_minor
            and release.age is not None and release.age >= CHILD_AGE_LIMIT)


def minor_reason(person: PersonCandidate, release: ReleaseRecord | None) -> str | None:
    """Why HSE-01 treats this person as a child, or ``None`` if it does not.

    * The release says under 18.
    * The face looks clearly young. This wins over paperwork that says adult.
    * The age is in doubt (unknown, or the estimate reaches below 18), and no
      matched release states an adult age.
    """
    if release is not None and (release.is_minor or
                                (release.age is not None and release.age < CHILD_AGE_LIMIT)):
        return "release states under 18"
    if appears_clearly_young(person):
        if release is not None and _release_states_adult(release):
            return (f"appears clearly young although the release states age {release.age}: "
                    "verify age before relying on it")
        return "appears clearly young"
    if person.age_band is AgeBand.AGE_CHECK:
        return None  # not clearly young: age_check_flag() asks for confirmation instead (HSE-04)
    in_doubt = person.age_band is AgeBand.UNKNOWN or (
        person.estimated_age_low is not None and person.estimated_age_low < CHILD_AGE_LIMIT)
    if in_doubt and not _release_states_adult(release):
        return "age not confirmed as 18 or over"
    return None


def is_possible_minor(person: PersonCandidate, release: ReleaseRecord | None) -> bool:
    return minor_reason(person, release) is not None


def is_brief_background(person: PersonCandidate, th: Thresholds) -> bool:
    """A small, unnamed face on screen for a moment: the measurable half of "incidental"."""
    if person.on_screen_name or person.spoken_name or person.public_figure_name:
        return False
    screen_s = sum(a.end_s - a.start_s for a in person.appearances)
    return (person.max_frame_share is not None and person.max_frame_share < th.incidental_max_frame_share
            and screen_s <= th.incidental_max_screen_s)


def age_check_flag(person: PersonCandidate, release: ReleaseRecord | None) -> RuleFlag | None:
    """HSE-04: one request to confirm age, unless the release already states an adult one.

    A warning, or only a note for someone who looks to be in their twenties. Either way the face stays covered
    in everything that leaves our servers until a person has confirmed the age."""
    if person.age_band is not AgeBand.AGE_CHECK or _release_states_adult(release):
        return None
    if person.clear_sightings < MIN_CLEAR_SIGHTINGS:
        why = "Seen too briefly to judge age"
    elif person.under_20_chance is not None and person.under_20_chance < LOOKS_YOUNG_MIN_UNDER_20:
        return flag("HSE-04", Severity.INFO, "Looks to be in their twenties. The software cannot rule out a late "
                    "teenager, so check that the release gives an adult age.")
    else:
        why = f"Could be anywhere from a teenager to {person.estimated_age_high}"
    return flag("HSE-04", Severity.WARN, f"{why}. Confirm they are 18 or over; if not, treat as a child.")


def _identification_breach(person: PersonCandidate, level: IdentificationLevel) -> str | None:
    shown = [n for n in (person.on_screen_name, person.spoken_name) if n]
    if level is IdentificationLevel.NONE and shown:
        return f"Release allows no identification, but name used: {', '.join(shown)}."
    if level is IdentificationLevel.FIRST_NAME:
        full = [n for n in shown if len(n.split()) > 1]
        if full:
            return f"Release allows first name only, but full name used: {', '.join(full)}."
    return None


def assess_minor(
    person: PersonCandidate,
    release: ReleaseRecord | None,
    clearance: ClearanceStatus,
    ctx: ProgrammeContext,
) -> tuple[ClearanceStatus, list[RuleFlag]]:
    """Apply s9 rules to a possible minor; returns the adjusted clearance and flags."""
    band = person.age_band
    band_text = {AgeBand.UNDER_16: "estimated under 16", AgeBand.AGE_16_17: "estimated 16-17",
                 AgeBand.ADULT: "estimated adult", AgeBand.UNKNOWN: "age not determined"}[band]
    if release is not None and release.age is not None:
        band_text += f"; release states age {release.age}"
    flags = [
        flag("HSE-01", Severity.HIGH,
             f"Treated as a child: {minor_reason(person, release) or 'possible under-18'}."),
        flag("CHD-01", Severity.HIGH, f"Possible minor ({band_text})."),
        flag("CHD-02", Severity.WARN,
             "Welfare and editorial justification must be assessed irrespective of consent."),
        flag("CHD-08", Severity.INFO, "Face not sent to any third-party recognition service."),
    ]
    # CHD-02: never auto-cleared, even with a signed release.
    if clearance is ClearanceStatus.LIKELY_CLEARED:
        clearance = ClearanceStatus.NEEDS_REVIEW

    # CHD-03 under HSE-01: parental consent is required for every under-18, not
    # only under-16s, so 16-17s without it are uncleared too.
    consent = release is not None and release.signed and bool(release.consent_by)
    if not consent:
        age = release.age if release is not None else None
        who = f"an under-18 (age {age})" if age is not None and age < CHILD_AGE_LIMIT else "a possible under-18"
        flags.append(flag("CHD-03", Severity.HIGH,
                          f"No signed parental consent on file for {who} (house policy HSE-01)."))
        clearance = ClearanceStatus.UNCLEARED

    # CHD-04: agreed identification level.
    if release is not None:
        breach = _identification_breach(person, release.identification_allowed)
        if breach:
            flags.append(flag("CHD-04", Severity.HIGH, breach))
            clearance = ClearanceStatus.UNCLEARED

    # CHD-05 / CHD-06: identifying features anywhere in the programme.
    features: dict[str, list[str]] = {}
    if person.on_screen_name:
        features.setdefault("name", []).append(f"caption '{person.on_screen_name}'")
    if person.spoken_name:
        features.setdefault("name", []).append(f"spoken '{person.spoken_name}'")
    for item in ctx.identifiers:
        if "identifying" not in item.attributes:
            continue  # on-screen text that identifies no one (e.g. a statistic caption)
        cat = _IDENTIFIER_CATEGORY.get(item.attributes["identifying"], "location")
        when = _tc(item.appearances[0].start_s) if item.appearances else "?"
        features.setdefault(cat, []).append(f"'{item.label}' at {when}")
    for loc in ctx.locations:
        features.setdefault("location", []).append(f"possible place {scored_names(loc)}")
    if features:
        detail = "; ".join(f"{k}: {', '.join(v)}" for k, v in sorted(features.items()))
        flags.append(flag("CHD-05", Severity.WARN, f"Identifying features in programme. {detail}"))
        if len(features) >= 2:
            flags.append(flag("CHD-06", Severity.HIGH,
                              f"Jigsaw risk: {len(features)} kinds of identifying information "
                              f"({', '.join(sorted(features))}) could be pieced together."))
            if clearance is ClearanceStatus.LIKELY_CLEARED:
                clearance = ClearanceStatus.NEEDS_REVIEW

    # CHD-07: archive material on screen with the child.
    for item in ctx.archive:
        if any(_overlaps(a, b) for a in item.appearances for b in person.appearances):
            flags.append(flag("CHD-07", Severity.HIGH,
                              f"Appears alongside archive material '{item.label}'."))
    return clearance, flags
