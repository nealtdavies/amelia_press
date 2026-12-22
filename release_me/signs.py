"""Business names on signs, vans and shop fronts that keep coming back (HSE-05).

The logo service knows well-known brands only. A local shop has no logo it could know, but its name can be
read. One shot of a shop front is fine; the same name in two or more camera shots is a possible undue
prominence, so it is listed for a person to check.

The text stage cannot tell a business name from any other wording, so names are reported as "wording", and
captions, the programme's own title and the channel's own brands are left out.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from .camera_shots import shots_at
from .compliance import is_own_brand
from .models import DetectedItem, Evidence, FindingType, TimeRange
from .own_graphics import title_tokens

MIN_LETTERS = 5  # shorter scraps are mostly misreadings
MAX_WORDS = 6  # a name, not a sentence
SAME_NAME_LIKENESS = 0.85  # allows one misread letter in a name of seven
KNOWN_LIKENESS = 0.7  # looser: "ANVIN" or "DEXTRA" on a sign already reported as Lanvin or 1Xtra
MIN_KNOWN_LETTERS = 4
# Words that two different businesses often share.
_COMMON_WORDS = frozenset({
    "street", "road", "lane", "high", "shop", "store", "stores", "market", "house", "home", "homes", "company",
    "limited", "open", "closed", "sale", "with", "from", "your", "this", "that", "welcome", "cafe", "hotel"})


@dataclass
class _Sign:
    text: str
    key: str
    confidence: float
    appearances: list[TimeRange] = field(default_factory=list)
    shots: set[int] = field(default_factory=set)


def _key(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.casefold()))


def _same_sign(a: str, b: str) -> bool:
    """Two readings of one sign: alike as a whole, or sharing a distinctive word ("DOG 1XTRA", "BOS XTRA")."""
    if SequenceMatcher(None, a, b).ratio() >= SAME_NAME_LIKENESS:
        return True
    words_a, words_b = ([w for w in key.split() if len(w) >= MIN_KNOWN_LETTERS and w not in _COMMON_WORDS]
                        for key in (a, b))
    return any(SequenceMatcher(None, x, y).ratio() >= SAME_NAME_LIKENESS
               or (min(len(x), len(y)) >= MIN_LETTERS and (x in y or y in x)) for x in words_a for y in words_b)


def _join_seen_together(signs: list[_Sign]) -> list[list[_Sign]]:
    """Gather wording that is mostly seen in the same shots: several lines of one notice, menu or shop front."""
    groups: list[list[_Sign]] = []
    for sign in signs:
        joined = [g for g in groups
                  if any(2 * len(sign.shots & s.shots) >= min(len(sign.shots), len(s.shots)) for s in g)]
        groups = [g for g in groups if g not in joined] + [[*(s for g in joined for s in g), sign]]
    return sorted(groups, key=lambda g: -len(set().union(*(s.shots for s in g))))


def _finding(group: list[_Sign]) -> DetectedItem:
    shots = set().union(*(s.shots for s in group))
    extra = len(group) - 1
    wording = "; ".join(f"\"{s.text}\"" for s in group)
    return DetectedItem(
        label=group[0].text + (f" (and {extra} more on the same sign)" if extra else ""),
        finding_type=FindingType.LOGO, confidence=max(s.confidence for s in group),
        appearances=sorted({(a.start_s, a.end_s): a for s in group for a in s.appearances}.values(),
                           key=lambda a: a.start_s),
        attributes={"brand_kind": "sign", "wording": " ".join(s.text for s in group)},
        evidence=[Evidence(kind="ocr", detail=(
            f"Read on screen in {len(shots)} different camera shots: {wording}. "
            "Check whether it is a business or product name."))])


def _already_reported(key: str, known_words: set[str]) -> bool:
    """Is this another reading, perhaps a poor one, of a sign that is already reported as a logo?"""
    return any(k in w or SequenceMatcher(None, w, k).ratio() >= KNOWN_LIKENESS
               for w in key.split() if len(w) >= MIN_KNOWN_LETTERS for k in known_words)


def _words_of(names: Sequence[str]) -> set[str]:
    return {w for name in names for w in _key(name).split() if len(w) >= MIN_KNOWN_LETTERS}


def is_known_wording(text: str, known: Sequence[str]) -> bool:
    """Does this lettering belong to something already reported under one of the ``known`` names?"""
    return _already_reported(_key(text), _words_of(known))


def _is_candidate(item: DetectedItem, title_words: set[str], own_brands: Sequence[str]) -> bool:
    words = _key(item.label).split()
    letters = sum(c.isalpha() for c in item.label)
    return (item.finding_type is FindingType.IDENTIFIER and item.attributes.get("text_kind") != "caption"
            and "identifying" not in item.attributes  # school, street or number plate: handled elsewhere
            and letters >= MIN_LETTERS and len(words) <= MAX_WORDS
            and not title_words.intersection(words) and not is_own_brand(item.label, own_brands))


def repeated_names(
    texts: Sequence[DetectedItem], starts: Sequence[float], min_shots: int, *, title: str = "",
    own_brands: Sequence[str] = (), known: Sequence[str] = (),
) -> list[DetectedItem]:
    """Wording seen in at least ``min_shots`` camera shots, most often seen first.

    ``known`` holds the names of, and the lettering read on, the logos already reported, so nothing is listed
    twice. The channel's own logos belong in it too.
    """
    title_words = set(title_tokens(title)) if title else set()
    known_words = _words_of((*known, *own_brands))
    signs: list[_Sign] = []
    for item in texts:
        key = _key(item.label)
        if not _is_candidate(item, title_words, own_brands) or _already_reported(key, known_words):
            continue
        sign = next((s for s in signs if _same_sign(s.key, key)), None)
        if sign is None:
            sign = _Sign(item.label, key, item.confidence)
            signs.append(sign)
        sign.appearances += item.appearances
        sign.shots |= shots_at((a.start_s for a in item.appearances), starts)
    repeated = sorted((s for s in signs if len(s.shots) >= min_shots), key=lambda s: -len(s.shots))
    return [_finding(group) for group in _join_seen_together(repeated)]
