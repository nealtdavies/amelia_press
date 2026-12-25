"""The one-minute version of a report: what a producer needs to know first.

Plain sentences built only from the findings, in order of urgency. Nothing is judged here; the same
counts can be reached by filtering the findings list. Used at the top of the web report and the PDF.
"""

from __future__ import annotations

from pydantic import BaseModel

from .corroboration import SUGGESTED
from .models import ClearanceStatus, Finding, FindingType, Report, Severity, TimeRange
from .review import Category, category_of
from .trademarks import TRADEMARK_LABEL

MAX_NAMES = 5
VISIT_GAP_S = 5.0
_SETTLED = (ClearanceStatus.LIKELY_CLEARED, ClearanceStatus.NOT_REQUIRED)
# A notice containing one of these says something was NOT covered or cannot be relied on, so it is never folded away.
_GAP_WORDS = ("not checked", "were not analysed", "were not checked", "not identified", "not configured", "could not",
              "too alike", "not listed", "be an animal or", "mock", "placeholder", "upload quality")


class KeyPoint(BaseModel):
    severity: Severity
    text: str
    finding_ids: list[str] = []


def visits(finding: Finding, gap_s: float = VISIT_GAP_S) -> list[TimeRange]:
    """Appearances for people to read: ones with only a short gap between them are shown as one.
    The blur list keeps every separate range."""
    joined: list[TimeRange] = []
    for a in sorted(finding.appearances, key=lambda a: a.start_s):
        if joined and a.start_s - joined[-1].end_s <= gap_s:
            joined[-1] = TimeRange(start_s=joined[-1].start_s, end_s=max(joined[-1].end_s, a.end_s))
        else:
            joined.append(TimeRange(start_s=a.start_s, end_s=a.end_s))
    return joined


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def screen_seconds(finding: Finding) -> float:
    return sum(a.end_s - a.start_s for a in finding.appearances)


def _names(findings: list[Finding]) -> str:
    ordered = sorted(findings, key=lambda f: -screen_seconds(f))
    shown = ", ".join(f.label for f in ordered[:MAX_NAMES])
    extra = len(ordered) - MAX_NAMES
    return f"{shown} and {extra} more" if extra > 0 else shown


def _count(finding: Finding) -> int:
    """How many things a grouped finding gathers (1 for an ordinary finding)."""
    value = finding.attributes.get("grouped", "1")
    return int(value) if value.isdigit() else 1


def _has(finding: Finding, *rules: str) -> bool:
    return any(f.rule_id in rules for f in finding.flags)


def key_points(report: Report) -> list[KeyPoint]:
    points: list[KeyPoint] = []

    def add(severity: Severity, found: list[Finding], text: str) -> None:
        if found:
            points.append(KeyPoint(severity=severity, text=text, finding_ids=[f.finding_id for f in found]))

    people = [f for f in report.findings if f.finding_type is FindingType.PERSON]
    open_people = [f for f in people if f.clearance not in _SETTLED or category_of(f) is Category.CHILDREN]
    glimpsed = [f for f in open_people if "grouped" in f.attributes]
    children = [f for f in open_people if category_of(f) is Category.CHILDREN and f not in glimpsed]
    adults = [f for f in open_people if f not in children and f not in glimpsed]
    add(Severity.HIGH, children, f"{_plural(len(children), 'person', 'people')} may be under 18. "
        "Confirm age and parental consent before broadcast.")
    for f in glimpsed:
        n = _count(f)
        if category_of(f) is Category.CHILDREN:
            add(Severity.HIGH, [f], f"{_plural(n, 'glimpse')} of young-looking faces. Check for children.")
        else:
            add(Severity.INFO, [f], f"{_plural(n, 'other glimpse')} of faces too brief or unclear to identify.")
    other = "other " if children else ""
    unreleased = [f for f in adults if f.clearance is ClearanceStatus.UNCLEARED]
    add(Severity.HIGH, unreleased, f"{_plural(len(unreleased), other + 'person', other + 'people')} on screen "
        f"{'has' if len(unreleased) == 1 else 'have'} no signed release on file.")
    partial = [f for f in adults if f.clearance is ClearanceStatus.NEEDS_REVIEW]
    add(Severity.WARN, partial, f"{_plural(len(partial), 'person', 'people')} may match a release: confirm.")
    check = [f for f in adults if any(x.rule_id == "HSE-04" and x.severity is not Severity.INFO for x in f.flags)]
    add(Severity.WARN, check, f"{_plural(len(check), 'person looks', 'people look')} young enough to need "
        "an age check.")
    twenties = [f for f in adults if _has(f, "HSE-04") and f not in check]
    add(Severity.INFO, twenties, f"{_plural(len(twenties), 'person looks', 'people look')} to be in their twenties: "
        "check that the release gives an adult age.")

    logos = [f for f in report.findings if f.finding_type is FindingType.LOGO and f.clearance not in _SETTLED]
    unclear = [f for f in logos if category_of(f) is Category.UNIDENTIFIED]
    named = [f for f in logos if f not in unclear]
    marks = [f for f in named if _has(f, "HSE-07")]
    add(Severity.WARN, marks, f"{_plural(len(marks), 'trade mark image')} to cover or clear: "
        f"{_names(marks).replace(TRADEMARK_LABEL, '')}.")
    signs = [f for f in named if f.attributes.get("brand_kind") == "sign"]
    add(Severity.WARN, signs, f"{_plural(len(signs), 'name')} on screen in more than one shot, possible undue "
        f"prominence: {_names(signs)}.")
    brands = [f for f in named if f not in marks and f not in signs]
    prominent = [f for f in brands if _has(f, "BRD-02", "BRD-03", "BRD-05", "BRD-06")]
    add(Severity.WARN, prominent, f"{_plural(len(prominent), 'well-known brand')} may be too prominent: "
        f"{_names(prominent)}.")
    others = [f for f in brands if f not in prominent]
    other = "other well-known brand" if prominent else "well-known brand"
    add(Severity.WARN, others, f"{_plural(len(others), other)} to cover or clear: {_names(others)}.")
    count = sum(_count(f) for f in unclear)
    add(Severity.WARN, unclear, f"{_plural(count, 'badge or logo', 'badges or logos')} the scan could not "
        "name: identify by eye.")

    art = [f for f in report.findings if f.finding_type is FindingType.ARTWORK and f.clearance not in _SETTLED]
    small = [f for f in art if "grouped" in f.attributes]
    large = [f for f in art if f not in small]
    add(Severity.WARN, large, f"{_plural(len(large), 'picture or artwork', 'pictures or artworks')} shown "
        "prominently or found online: may need a licence.")
    count = sum(_count(f) for f in small)
    add(Severity.INFO, small, f"{_plural(count, 'small picture')} in the background.")
    music = [f for f in report.findings if f.finding_type is FindingType.MUSIC
             and f.clearance is ClearanceStatus.UNCLEARED]
    add(Severity.HIGH, music, f"{_plural(len(music), 'music track')} without a licence on file: {_names(music)}.")
    facts = [f for f in report.findings if f.finding_type is FindingType.FACT]
    disputed = [f for f in facts if f.attributes.get("verification") == "disputed"]
    unproven = [f for f in facts if f.attributes.get("verification") in ("unverified", "partially_verified")]
    add(Severity.HIGH, disputed, f"{_plural(len(disputed), 'fact')} contradicted by a trusted source.")
    add(Severity.WARN, unproven, f"{_plural(len(unproven), 'fact')} of {len(facts)} could not be confirmed by three "
        "independent sources.")
    places = [f for f in report.findings if f.finding_type is FindingType.LOCATION]
    add(Severity.INFO, places, f"{_plural(len(places), 'place')} suggested, to be confirmed: "
        f"{_names(places).replace(SUGGESTED, '')}.")
    for difference in report.show_data.differences if report.show_data else []:
        points.append(KeyPoint(severity=Severity.WARN, text=difference))
    order = {Severity.HIGH: 0, Severity.WARN: 1, Severity.INFO: 2}
    return sorted(points, key=lambda p: order[p.severity])


def split_notices(notices: list[str]) -> tuple[list[str], list[str]]:
    """(gaps the reader must see, notes on how the scan was done)."""
    gaps = [n for n in notices if any(w in n.lower() for w in _GAP_WORDS)]
    return gaps, [n for n in notices if n not in gaps]
