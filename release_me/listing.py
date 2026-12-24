"""How much a project wants listed: every find, the standard list, or only what is prominent.

The scan always looks for everything and ``report.json`` always holds everything. The level decides only what the
reviewer is shown, so it can be changed at any time without scanning (or paying) again, and the report always says how
many finds were left out.

Three things are listed whatever the level: anything the reviewer has already decided on, anything with a
high-severity flag, and anyone who could be under 18. Artwork, music and facts have no level and are always in full.

| | everything | standard | prominent |
|---|---|---|---|
| Logos | every one, and wording seen in a single shot | big brands, unnamed badges, wording in 2+ shots | close-ups
  and long shots |
| People | everyone | all but passers-by who are clearly adults | named, or on screen for a while |
| Places | every match, however weak | a fair match, or named in the programme | only if named in the programme |
"""

from __future__ import annotations

from collections.abc import Collection
from enum import Enum

from pydantic import BaseModel

from .models import Finding, FindingType, Report, Severity

# A main person: on screen for this share of the programme, but never asked for more than this many seconds. In five
# scanned programmes the presenters and contributors were all above it and the passing faces below. A product default,
# not a published figure.
MAIN_PERSON_SHARE = 0.01
MAIN_PERSON_MAX_S = 30.0
# Corroboration marks a place nothing supports with this attribute.
WEAK_PLACE = "weak_match"


class Level(str, Enum):
    EVERYTHING = "everything"
    STANDARD = "standard"
    PROMINENT = "prominent"


class ScanLevels(BaseModel):
    logos: Level = Level.STANDARD
    people: Level = Level.STANDARD
    places: Level = Level.STANDARD


LEVEL_CHOICES: dict[str, tuple[str, dict[Level, str]]] = {
    "logos": ("Logos and business names", {
        Level.EVERYTHING: "Every one found, even a shop sign seen once",
        Level.STANDARD: "Big brands, unnamed badges, and any name seen in two or more shots",
        Level.PROMINENT: "Only close-ups and long shots"}),
    "people": ("People", {
        Level.EVERYTHING: "Everyone, including passers-by",
        Level.STANDARD: "Everyone except adults who pass by in the background",
        Level.PROMINENT: "Main people only"}),
    "places": ("Places", {
        Level.EVERYTHING: "Every suggestion, however weak",
        Level.STANDARD: "Suggestions of 45% or more, or named in the programme",
        Level.PROMINENT: "Only places named in the programme"}),
}


def _rules(finding: Finding) -> set[str]:
    return {f.rule_id for f in finding.flags}


def _always(finding: Finding) -> bool:
    """High-severity flags, and anyone whose age is in doubt (a group of glimpses stays as its one row)."""
    if any(f.severity is Severity.HIGH for f in finding.flags):
        return True
    return finding.finding_type is FindingType.PERSON and (
        "grouped" in finding.attributes
        or any(f.rule_id == "HSE-04" and f.severity is Severity.WARN for f in finding.flags))


def is_one_shot_wording(finding: Finding) -> bool:
    return finding.attributes.get("brand_kind") == "sign" and finding.attributes.get("shots") in ("0", "1")


def _logo_level(finding: Finding) -> Level:
    if is_one_shot_wording(finding):
        return Level.EVERYTHING
    return Level.PROMINENT if _rules(finding) & {"BRD-02", "BRD-03"} else Level.STANDARD


def _person_level(finding: Finding, duration_s: float) -> Level:
    if "HSE-02" in _rules(finding):
        return Level.EVERYTHING
    screen_s = sum(a.end_s - a.start_s for a in finding.appearances)
    named = finding.release_match is not None or "identified_as" in finding.attributes
    main = named or screen_s >= min(MAIN_PERSON_MAX_S, MAIN_PERSON_SHARE * duration_s)
    return Level.PROMINENT if main else Level.STANDARD


def _place_level(finding: Finding) -> Level:
    if WEAK_PLACE in finding.attributes:
        return Level.EVERYTHING
    unnamed = finding.attributes.get("corroboration", "").startswith("none")
    return Level.STANDARD if unnamed else Level.PROMINENT


# Which findings a project at each level sees: its own kind and anything more prominent.
_SHOWN = {Level.EVERYTHING: set(Level), Level.STANDARD: {Level.STANDARD, Level.PROMINENT},
          Level.PROMINENT: {Level.PROMINENT}}


def is_listed(finding: Finding, levels: ScanLevels, duration_s: float) -> bool:
    if _always(finding):
        return True
    if finding.finding_type is FindingType.LOGO:
        return _logo_level(finding) in _SHOWN[levels.logos]
    if finding.finding_type is FindingType.PERSON:
        return _person_level(finding, duration_s) in _SHOWN[levels.people]
    if finding.finding_type is FindingType.LOCATION:
        return _place_level(finding) in _SHOWN[levels.places]
    return True


_WORDS = {FindingType.LOGO: ("logo or business name", "logos or business names"),
          FindingType.PERSON: ("person", "people"), FindingType.LOCATION: ("place", "places")}


def apply_levels(report: Report, levels: ScanLevels, decided: Collection[str] = ()) -> Report:
    """``report`` with only what these levels list, and a notice saying what was left out."""
    listed = [f for f in report.findings
              if f.finding_id in decided or is_listed(f, levels, report.media.duration_s)]
    shown = {f.finding_id for f in listed}
    counts = {kind: sum(f.finding_type is kind and f.finding_id not in shown for f in report.findings)
              for kind in _WORDS}
    left_out = ", ".join(f"{n} {_WORDS[kind][n != 1]}" for kind, n in counts.items() if n)
    if not left_out:
        return report
    notice = (f"Not listed, because of this project's scan settings: {left_out}. Change the settings to see them; "
              "nothing has to be scanned again.")
    return report.model_copy(update={"findings": listed, "notices": [*report.notices, notice]})
