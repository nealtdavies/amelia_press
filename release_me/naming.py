"""Names given by a person: the list typed in before a scan, and "this is Angela Rayner" in the review.

Many signed releases have no photo, so nothing but a caption or a mention could tie the name to a face. A production
can type the names of everyone with a signed release, and the reviewer then says who each face is. The software never
puts a name to a face by itself here: it only offers the production's own list.

Like a merge, a name is a recorded, reversible decision (``review.names``) that the report is *viewed* through;
``report.json`` is never changed. A name never makes a possible child an adult: flags about age stay unless the
release itself states an adult age, and a release for someone under 18 moves the person to Children.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from .compliance import CHILD_AGE_LIMIT, flag
from .matching import normalise_name
from .models import ClearanceStatus, Evidence, Finding, ReleaseMatch, ReleaseRecord, Report, Severity, utcnow

MAX_NAMES = 500  # on one list
MAX_NAME_CHARS = 120
AGE_RULE = "HSE-04"
CHILD_RULES = ("HSE-01", "CHD-01")
GROUPED = "grouped"  # the attribute on a row that gathers several different people


class NamedPerson(BaseModel):
    """Who the reviewer said a person is. The release is kept as it stood then, whatever happens to the list."""

    release: ReleaseRecord
    reviewer: str
    initials: str
    user_id: str | None = None
    named_at: datetime = Field(default_factory=utcnow)


class NameListError(ValueError):
    """The typed list could not be used. The message is safe to show."""


def parse_names(text: str, list_id: str, already: list[ReleaseRecord]) -> list[ReleaseRecord]:
    """One person a line: the name, then if wanted a role and an age, separated by commas. Added to ``already``."""
    records = list(already)
    known = {normalise_name(r.full_name) for r in already}
    used = {r.release_id for r in already}
    number = 0
    for line in text.splitlines():
        parts = [" ".join(p.split()) for p in line.split(",")]
        parts = [p for p in parts if p]
        if not parts:
            continue
        name, *rest = parts
        if len(name) < 2 or len(name) > MAX_NAME_CHARS or not name.isprintable() or not any(c.isalpha() for c in name):
            raise NameListError(f"\u201c{name[:40]}\u201d does not look like a name. Put one person on each line.")
        ages = [p for p in rest if p.isdecimal()]
        if len(ages) > 1 or any(int(a) > 120 for a in ages):
            raise NameListError(f"The age for {name} is not clear. Write it like this: {name}, farmer, 42")
        if normalise_name(name) in known:
            continue
        known.add(normalise_name(name))
        number += 1
        while f"N-{list_id[:8]}-{number}" in used:
            number += 1
        age = int(ages[0]) if ages else None
        records.append(ReleaseRecord(
            release_id=f"N-{list_id[:8]}-{number}", full_name=name, age=age,
            profession=", ".join(p for p in rest if not p.isdecimal())[:MAX_NAME_CHARS] or None,
            is_minor=age is not None and age < CHILD_AGE_LIMIT))
    if len(records) == len(already):
        raise NameListError("There is no new name in that list.")
    if len(records) > MAX_NAMES:
        raise NameListError(f"A list can hold {MAX_NAMES} names.")
    return records


def states_adult(release: ReleaseRecord) -> bool:
    return not release.is_minor and release.age is not None and release.age >= CHILD_AGE_LIMIT


def states_child(release: ReleaseRecord) -> bool:
    return release.is_minor or (release.age is not None and release.age < CHILD_AGE_LIMIT)


def name_finding(finding: Finding, named: NamedPerson) -> Finding:
    """``finding`` as the person the reviewer said it is."""
    release = named.release
    flags = list(finding.flags)
    if states_adult(release):
        flags = [f for f in flags if f.rule_id != AGE_RULE]
    if states_child(release) and not any(f.rule_id in CHILD_RULES for f in flags):
        flags.insert(0, flag("HSE-01", Severity.HIGH, "The release for this person states under 18."))
    said = Evidence(kind="named_by_reviewer", detail=f"Named by {named.reviewer} from the list of signed releases"
                    if release.signed else f"Named by {named.reviewer}. The release is NOT signed")
    others = [m for m in (finding.release_match, *finding.alternative_matches)
              if m is not None and m.release_id != release.release_id]
    return finding.model_copy(update={
        "label": release.full_name, "confidence": 1.0, "flags": flags,
        "clearance": finding.clearance if release.signed else ClearanceStatus.UNCLEARED,
        "release_match": ReleaseMatch(release_id=release.release_id, full_name=release.full_name, confidence=1.0,
                                      evidence=[said]),
        "alternative_matches": others,
        "attributes": {**finding.attributes, "named_by": named.reviewer},
    })


def apply_names(report: Report, names: dict[str, NamedPerson]) -> Report:
    """``report`` with the reviewer's names. Returns ``report`` itself when nobody is named."""
    if not names:
        return report
    used = {n.release.release_id for n in names.values()}
    return report.model_copy(update={
        "findings": [name_finding(f, names[f.finding_id]) if f.finding_id in names else f for f in report.findings],
        "unmatched_releases": [r for r in report.unmatched_releases if r.release_id not in used]})


def clears(finding: Finding, release: ReleaseRecord) -> bool:
    """Does saying who this is settle it? Yes with a signed release, unless their age is still in question."""
    after = name_finding(finding, NamedPerson(release=release, reviewer="-", initials="--"))
    return release.signed and not any(f.rule_id in (AGE_RULE, *CHILD_RULES) for f in after.flags)
