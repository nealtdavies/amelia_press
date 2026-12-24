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
from typing import Any

from .camera_shots import shots_at
from .compliance import is_own_brand
from .corroboration import BROAD_PLACES
from .merging import union_ranges
from .models import Box, DetectedItem, Evidence, FindingType, TimeRange
from .own_graphics import title_tokens

# Lettering as a share of the picture height. Repeated names a person agreed with measured 0.025 and up; menus on
# a computer screen and small print on packets measured 0.018 and down (docs/BRANDS.md).
MIN_LETTER_HEIGHT = 0.02
MIN_LETTERS = 5  # shorter scraps are mostly misreadings
MAX_WORDS = 6  # a name, not a sentence
SAME_NAME_LIKENESS = 0.85  # allows one misread letter in a name of seven
KNOWN_LIKENESS = 0.7  # looser: "ANVIN" or "DEXTRA" on a sign already reported as Lanvin or 1Xtra
MIN_KNOWN_LETTERS = 4
# Wording that shares half its shots with a brand seen three times as often is that brand's packaging or shop.
BESIDE_BRAND_SHARE = 0.5
BESIDE_BRAND_TIMES = 3
# Words that two different businesses often share.
COMMON_WORDS = frozenset({
    "street", "road", "lane", "high", "shop", "store", "stores", "market", "house", "home", "homes", "company",
    "limited", "open", "closed", "sale", "with", "from", "your", "this", "that", "welcome", "cafe", "hotel"})


# Left out of a brand's name when looking for it in writing: "Sharp Corporation" is written "SHARP".
COMPANY_WORDS = frozenset({"company", "corporation", "limited", "ltd", "inc", "plc"})


@dataclass
class _Sign:
    text: str
    key: str
    confidence: float
    appearances: list[TimeRange] = field(default_factory=list)
    boxes: list[Box] = field(default_factory=list)  # where it is on screen, each time it was read
    shots: set[int] = field(default_factory=set)


def _key(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.casefold()))


def _same_sign(a: str, b: str) -> bool:
    """Two readings of one sign: alike as a whole, or sharing a distinctive word ("DOG 1XTRA", "BOS XTRA")."""
    if SequenceMatcher(None, a, b).ratio() >= SAME_NAME_LIKENESS:
        return True
    words_a, words_b = ([w for w in key.split() if len(w) >= MIN_KNOWN_LETTERS and w not in COMMON_WORDS]
                        for key in (a, b))
    return any(SequenceMatcher(None, x, y).ratio() >= SAME_NAME_LIKENESS
               or (min(len(x), len(y)) >= MIN_LETTERS and (x in y or y in x)) for x in words_a for y in words_b)


def _join_seen_together(signs: list[_Sign]) -> list[list[_Sign]]:
    """Gather wording that is mostly seen in the same shots: several lines of one notice, menu or shop front.

    ``signs`` come most seen first. Each is compared with the first sign of a group, never with the others: if
    any member would do, A joins B, B joins C, and wording that never appeared together ends up as one row.
    """
    groups: list[list[_Sign]] = []
    for sign in signs:
        group = next((g for g in groups if 2 * len(sign.shots & g[0].shots) >= len(sign.shots)), None)
        if group is None:
            groups.append([sign])
        else:
            group.append(sign)
    return sorted(groups, key=lambda g: -len(set().union(*(s.shots for s in g))))


def _note_beside_brands(signs: list[_Sign], brands: Sequence[DetectedItem], starts: Sequence[float]) -> list[_Sign]:
    """Add wording from a brand's own packaging or shop to that brand's evidence. Returns the other signs."""
    seen = [(brand, shots_at([*(a.start_s for a in brand.appearances), *(b.t_s for b in brand.boxes)], starts))
            for brand in brands]
    beside: dict[int, list[_Sign]] = {}
    others: list[_Sign] = []
    for sign in signs:
        shared = {i: len(sign.shots & shots) for i, (_, shots) in enumerate(seen)
                  if len(shots) >= BESIDE_BRAND_TIMES * len(sign.shots)}
        best = max(shared, key=lambda i: shared[i], default=None)
        if best is None or shared[best] < BESIDE_BRAND_SHARE * len(sign.shots):
            others.append(sign)
        else:
            beside.setdefault(best, []).append(sign)
    for i, found in beside.items():
        wording = "; ".join(f"\"{s.text}\" ({len(s.shots)} shots)" for s in found)
        seen[i][0].evidence.append(Evidence(kind="ocr", detail=f"Other wording mostly seen beside it: {wording}."))
    return others


def _outlines(group: list[_Sign]) -> list[Box]:
    """One outline for each moment, round all the lines of a sign that were read then."""
    moments: dict[float, list[Box]] = {}
    for box in (b for sign in group for b in sign.boxes):
        moments.setdefault(box.t_s, []).append(box)
    out: list[Box] = []
    for t_s, lines in sorted(moments.items()):
        x, y = min(b.x for b in lines), min(b.y for b in lines)
        right, bottom = max(b.x + b.w for b in lines), max(b.y + b.h for b in lines)
        out.append(Box(t_s=t_s, x=x, y=y, w=round(min(right, 1.0) - x, 4), h=round(min(bottom, 1.0) - y, 4)))
    return out


def _finding(group: list[_Sign]) -> DetectedItem:
    shots = set().union(*(s.shots for s in group))
    extra = len(group) - 1
    wording = "; ".join(f"\"{s.text}\"" for s in group)
    return DetectedItem(
        label=group[0].text + (f" (and {extra} more on the same sign)" if extra else ""),
        finding_type=FindingType.LOGO, confidence=max(s.confidence for s in group),
        appearances=sorted({(a.start_s, a.end_s): a for s in group for a in s.appearances}.values(),
                           key=lambda a: a.start_s),
        boxes=_outlines(group),
        attributes={"brand_kind": "sign", "wording": " ".join(s.text for s in group)},
        evidence=[Evidence(kind="ocr", detail=(
            f"Read on screen in {len(shots)} camera shot{'' if len(shots) == 1 else 's'}: {wording}. "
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
            and float(item.attributes.get("text_height", 1)) >= MIN_LETTER_HEIGHT
            and letters >= MIN_LETTERS and len(words) <= MAX_WORDS
            and not BROAD_PLACES.issuperset(words)  # "CORNWALL" on a map
            and not title_words.intersection(words) and not is_own_brand(item.label, own_brands))


def _is_written(name: list[str], paragraphs: Sequence[str]) -> bool:
    """Is the whole name there, exactly: together in one paragraph, or each word as a paragraph of its own?

    Nothing looser: "milk Chocolate" beside a "Hotel" sign is not Hotel Chocolat, and "sharp edges" is not Sharp.
    """
    if all(word in paragraphs for word in name):
        return True
    return len(name) > 1 and any(f" {' '.join(name)} " in f" {p} " for p in paragraphs)


def _count_written_names(texts: Sequence[DetectedItem], brands: Sequence[DetectedItem], starts: Sequence[float],
                         title_words: set[str]) -> None:
    """Add to each brand the moments where its name was read but its logo was not picked up.

    The logo service misses logos whose name the text reader still reads, for instance on a row of boxes. Without
    these moments the brand is counted in too few shots, and they are missing from the list of what to blur.
    """
    moments: dict[float, list[tuple[str, Box, DetectedItem]]] = {}
    for item in texts:
        if (item.finding_type is not FindingType.IDENTIFIER or item.attributes.get("text_kind") == "caption"
                or float(item.attributes.get("text_height", 0)) < MIN_LETTER_HEIGHT):
            continue
        for box in item.boxes:
            moments.setdefault(box.t_s, []).append((_key(item.label), box, item))
    for brand in brands:
        name = [w for w in _key(brand.label).split() if w not in COMPANY_WORDS]
        if "(possibly" in brand.label or sum(map(len, name)) < MIN_KNOWN_LETTERS:
            continue  # a doubtful or very short name would match too much
        found: list[Box] = []
        ranges: list[TimeRange] = []
        for t_s, read in sorted(moments.items()):
            paragraphs = [key for key, _, _ in read]
            if (any(a.start_s <= t_s <= a.end_s for a in brand.appearances) or not _is_written(name, paragraphs)
                    or (title_words and title_words.issubset(" ".join(paragraphs).split()))):  # our own title card
                continue
            parts = [(box, item) for key, box, item in read if set(name) & set(key.split())]
            found += _outlines([_Sign("", "", 0.0, boxes=[box for box, _ in parts])])
            ranges += [a for _, item in parts for a in item.appearances if a.start_s <= t_s <= a.end_s]
        if not found:
            continue
        count = len(shots_at((b.t_s for b in found), starts))
        brand.appearances = union_ranges([*brand.appearances, *ranges])
        brand.boxes = sorted([*brand.boxes, *found], key=lambda b: b.t_s)
        brand.evidence.append(Evidence(kind="ocr", detail=(
            f"Its name was also read on screen where the logo itself was not picked up, in {count} more camera "
            f"shot{'' if count == 1 else 's'}.")))


def read_names(
    texts: Sequence[DetectedItem], starts: Sequence[float], min_shots: int, *, title: str = "",
    own_brands: Sequence[str] = (), known: Sequence[str] = (), brands: Sequence[DetectedItem] = (),
) -> tuple[list[DetectedItem], list[DetectedItem]]:
    """Wording read on screen: what was seen in at least ``min_shots`` camera shots, most often seen first, and
    separately what was seen in fewer, which only a project that asks for everything lists (``listing.py``).

    ``known`` holds the names of, and the lettering read on, the logos already reported, so nothing is listed
    twice. The channel's own logos belong in it too. ``brands`` are the logo findings with a name; wording mostly
    seen beside one of them is noted there instead. The channel's own are ignored: they can be in every shot.
    """
    title_words = set(title_tokens(title)) if title else set()
    theirs = [b for b in brands if not is_own_brand(b.label, own_brands)]
    _count_written_names(texts, theirs, starts, title_words)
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
        sign.boxes += item.boxes
        # every sighting, as for a brand: one long appearance can run across several camera shots
        sign.shots |= shots_at([*(a.start_s for a in item.appearances), *(b.t_s for b in item.boxes)], starts)
    repeated = sorted((s for s in signs if len(s.shots) >= min_shots), key=lambda s: -len(s.shots))
    others = _note_beside_brands(repeated, theirs, starts)
    fewer = sorted((s for s in signs if len(s.shots) < min_shots), key=lambda s: min(s.shots, default=0))
    return ([_finding(group) for group in _join_seen_together(others)],
            [_finding(group) for group in _join_seen_together(fewer)])


def repeated_names(texts: Sequence[DetectedItem], starts: Sequence[float], min_shots: int,
                   **about: Any) -> list[DetectedItem]:
    """The first part of ``read_names``."""
    return read_names(texts, starts, min_shots, **about)[0]
