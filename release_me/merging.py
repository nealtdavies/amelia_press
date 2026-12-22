"""Reviewer merges: two person findings the reviewer says are one person.

Face matching can leave the same person as two findings (a turned head, a hat, a
different lens). Only a human can say that they are one person, so the reviewer
makes the call and the report is *viewed* through it: ``report.json`` is never
changed, and the merge is a recorded, reversible decision (``review.merges``).

A merged finding is built so that it can only get harder to clear, never easier:

* clearance is the stricter of the two (uncleared > needs review > likely
  cleared > not required);
* every rule flag from either finding is kept;
* if the two were matched to different release forms, the clearance is at least
  "needs review" and the other release is listed as an alternative match;
* the merged finding keeps the id of the one the reviewer kept.

Merges are kept flat: ``merges`` maps each absorbed id straight to the id that
survives, never to another absorbed id.
"""

from __future__ import annotations

from .models import ClearanceStatus, Evidence, Finding, FindingType, Report, RuleFlag, TimeRange

# Strictest first.
_STRICTNESS = {
    ClearanceStatus.UNCLEARED: 3,
    ClearanceStatus.NEEDS_REVIEW: 2,
    ClearanceStatus.LIKELY_CLEARED: 1,
    ClearanceStatus.NOT_REQUIRED: 0,
}


def _stricter(a: ClearanceStatus, b: ClearanceStatus) -> ClearanceStatus:
    return a if _STRICTNESS[a] >= _STRICTNESS[b] else b


def union_ranges(ranges: list[TimeRange]) -> list[TimeRange]:
    """Sorted, with overlapping or touching ranges joined."""
    joined: list[TimeRange] = []
    for r in sorted(ranges, key=lambda x: (x.start_s, x.end_s)):
        if joined and r.start_s <= joined[-1].end_s:
            joined[-1] = TimeRange(start_s=joined[-1].start_s, end_s=max(joined[-1].end_s, r.end_s))
        else:
            joined.append(TimeRange(start_s=r.start_s, end_s=r.end_s))
    return joined


def _unique_flags(flags: list[RuleFlag]) -> list[RuleFlag]:
    seen: set[tuple[str, str]] = set()
    kept: list[RuleFlag] = []
    for flag in flags:
        key = (flag.rule_id, flag.message)
        if key not in seen:
            seen.add(key)
            kept.append(flag)
    return kept


def _unique_evidence(items: list[Evidence]) -> list[Evidence]:
    seen: set[str] = set()
    kept: list[Evidence] = []
    for item in items:
        key = item.model_dump_json()
        if key not in seen:
            seen.add(key)
            kept.append(item)
    return kept


def combine(keep: Finding, absorbed: Finding) -> Finding:
    """One finding standing for ``keep`` and ``absorbed`` together."""
    clearance = _stricter(keep.clearance, absorbed.clearance)
    release_match = keep.release_match or absorbed.release_match
    alternatives = list(keep.alternative_matches)
    for extra in (absorbed.release_match, *absorbed.alternative_matches):
        if extra is not None and extra != release_match and extra not in alternatives:
            alternatives.append(extra)
    if (keep.release_match and absorbed.release_match
            and keep.release_match.release_id != absorbed.release_match.release_id):
        clearance = _stricter(clearance, ClearanceStatus.NEEDS_REVIEW)  # two different people's forms
    attributes = dict(keep.attributes)
    merged_from = [x for x in (keep.attributes.get("merged_from"), absorbed.finding_id,
                               absorbed.attributes.get("merged_from")) if x]
    attributes["merged_from"] = ", ".join(merged_from)
    return keep.model_copy(update={
        "clearance": clearance,
        "appearances": union_ranges([*keep.appearances, *absorbed.appearances]),
        "boxes": sorted([*keep.boxes, *absorbed.boxes], key=lambda b: b.t_s),
        "flags": _unique_flags([*keep.flags, *absorbed.flags]),
        "evidence": _unique_evidence([*keep.evidence, *absorbed.evidence]),
        "release_match": release_match,
        "alternative_matches": alternatives,
        "attributes": attributes,
    })


def apply_merges(report: Report, merges: dict[str, str]) -> Report:
    """``report`` as the reviewer sees it. Returns ``report`` itself when nothing is merged."""
    if not merges:
        return report
    by_id = {f.finding_id: f for f in report.findings}
    groups: dict[str, list[str]] = {}
    for absorbed, kept in merges.items():
        if absorbed in by_id and kept in by_id:
            groups.setdefault(kept, []).append(absorbed)
    absorbed_ids = {a for members in groups.values() for a in members}
    findings: list[Finding] = []
    for finding in report.findings:
        if finding.finding_id in absorbed_ids:
            continue
        for member in sorted(groups.get(finding.finding_id, [])):
            finding = combine(finding, by_id[member])
        findings.append(finding)
    return report.model_copy(update={"findings": findings})


def is_person(finding: Finding) -> bool:
    return finding.finding_type is FindingType.PERSON
