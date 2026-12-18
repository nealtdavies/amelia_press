"""Match tracked people to production release records.

Each signal yields a score in [0, 1]; the confidence is a weighted mean over
the signals that are actually *available* for that pair, so a missing signal
neither helps nor penalises. A minimum of one identity signal (face similarity
or name) is required for any match.

Weights are initial engineering defaults, to be calibrated against a labelled
validation set before production use (see docs/ARCHITECTURE.md §6).
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

from .models import Evidence, PersonCandidate, ReleaseMatch, ReleaseRecord

WEIGHTS: dict[str, float] = {
    "face_similarity": 0.60,
    "name_match": 0.25,
    "age_consistency": 0.08,
    "profession_match": 0.07,
}
IDENTITY_SIGNALS = frozenset({"face_similarity", "name_match"})
MIN_REPORTABLE = 0.35
LIKELY_THRESHOLD = 0.80


def normalise_name(name: str) -> str:
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z ]", "", folded.lower()).strip()


def name_similarity(a: str, b: str) -> float:
    """Order-insensitive token similarity (handles 'Smith, Jane' vs 'Jane Smith')."""
    ta, tb = sorted(normalise_name(a).split()), sorted(normalise_name(b).split())
    if not ta or not tb:
        return 0.0
    return SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio()


def _age_score(person: PersonCandidate, age: int) -> float:
    lo, hi = person.estimated_age_low, person.estimated_age_high
    if lo is None or hi is None:
        return -1.0  # unavailable
    if lo <= age <= hi:
        return 1.0
    distance = min(abs(age - lo), abs(age - hi))
    return max(0.0, 1.0 - distance / 15.0)


def score_pair(person: PersonCandidate, release: ReleaseRecord) -> ReleaseMatch | None:
    signals: dict[str, float] = {}
    evidence: list[Evidence] = []

    if release.release_id in person.reference_similarity:
        s = person.reference_similarity[release.release_id]
        signals["face_similarity"] = s
        evidence.append(Evidence(kind="face_similarity",
                                 detail=f"Face vs release reference image: {s:.0%}",
                                 weight=WEIGHTS["face_similarity"]))

    names = [(n, src) for n, src in ((person.on_screen_name, "on-screen caption"),
                                     (person.spoken_name, "transcript")) if n]
    if names:
        best_name, best_src = max(names, key=lambda ns: name_similarity(ns[0], release.full_name))
        s = name_similarity(best_name, release.full_name)
        signals["name_match"] = s
        evidence.append(Evidence(kind="name_match",
                                 detail=f"'{best_name}' ({best_src}) vs '{release.full_name}': {s:.0%}",
                                 weight=WEIGHTS["name_match"]))

    if not IDENTITY_SIGNALS & signals.keys():
        return None

    if release.age is not None:
        s = _age_score(person, release.age)
        if s >= 0:
            signals["age_consistency"] = s
            evidence.append(Evidence(kind="age_consistency",
                                     detail=f"Estimated {person.estimated_age_low}-"
                                            f"{person.estimated_age_high} vs stated {release.age}: {s:.0%}",
                                     weight=WEIGHTS["age_consistency"]))

    if release.profession and person.on_screen_role:
        s = name_similarity(person.on_screen_role, release.profession)
        signals["profession_match"] = s
        evidence.append(Evidence(kind="profession_match",
                                 detail=f"Caption role '{person.on_screen_role}' vs "
                                        f"'{release.profession}': {s:.0%}",
                                 weight=WEIGHTS["profession_match"]))

    total_weight = sum(WEIGHTS[k] for k in signals)
    confidence = sum(WEIGHTS[k] * v for k, v in signals.items()) / total_weight
    # Single weak-identity guard: name alone cannot exceed the review threshold.
    if "face_similarity" not in signals:
        confidence = min(confidence, LIKELY_THRESHOLD - 0.01)
    return ReleaseMatch(release_id=release.release_id, full_name=release.full_name,
                        confidence=round(confidence, 4), evidence=evidence)


def rank_matches(person: PersonCandidate, releases: list[ReleaseRecord]) -> list[ReleaseMatch]:
    matches = [m for r in releases if (m := score_pair(person, r))]
    return sorted((m for m in matches if m.confidence >= MIN_REPORTABLE),
                  key=lambda m: m.confidence, reverse=True)
