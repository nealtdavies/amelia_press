"""Corroborating Google's landmark matches against what the programme itself says and shows.

Landmark detection on its own is noisy: on a programme set in the Cotswolds it also suggested a bridge in
Iowa, a museum in Michigan and a square in Buenos Aires. A real location is usually named in the speech or
on screen. So each landmark is checked against the transcript and the on-screen text:

* named in the speech or on screen: kept, with the quote and time as evidence;
* not named, but Google is fairly sure (``LANDMARK_ALONE_MIN``): kept, labelled as Google's match alone;
* not named and below that: not reported, and named in a notice so nothing disappears silently.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .models import DetectedItem, Evidence, FindingType, TranscriptSegment

# Google's own score for a landmark with nothing in the programme to support it. Chosen on one
# programme (the wrong matches there scored 0.16 to 0.39, the right one 0.46); to be validated.
LANDMARK_ALONE_MIN = 0.45
MIN_TOKEN_LENGTH = 4
# Every distinctive word of a place name must be heard or seen within this many seconds of the first.
MENTION_SPAN_S = 20.0
# Words that describe a kind of place rather than name one; matching on them proves nothing.
GENERIC_PLACE_WORDS = frozenset({
    "museum", "village", "bridge", "market", "house", "houses", "church", "castle", "cathedral", "covered",
    "street", "square", "plaza", "park", "tower", "station", "harbour", "harbor", "college", "school",
    "hall", "centre", "center", "abbey", "palace", "garden", "gardens", "gallery", "library", "theatre",
    "theater", "national", "american", "innovation", "history", "historic", "memorial", "monument",
    "building", "buildings", "airport", "island", "mountain", "river", "lake", "beach", "stadium", "arena",
    "restaurant", "hotel", "cafe", "store", "shop", "road", "lane", "court", "green", "field",
})

# Places so big that naming one says nothing about which landmark is in the picture. "Minchinhampton" supports
# Minchinhampton Market House; "London" once supported both London Bridge and the Tower of London for one shot.
BROAD_PLACES = frozenset({
    "london", "birmingham", "manchester", "liverpool", "leeds", "sheffield", "bristol", "newcastle", "nottingham",
    "leicester", "edinburgh", "glasgow", "cardiff", "belfast", "dublin", "england", "scotland", "wales", "ireland",
    "britain", "british", "united", "kingdom", "europe", "paris", "berlin", "madrid", "rome", "amsterdam", "york",
    "angeles", "sydney", "melbourne", "australia", "america", "states", "france", "germany", "spain", "italy",
})


@dataclass(frozen=True)
class Mention:
    source: str  # "speech" or "on-screen text"
    t_s: float
    word: str


def distinctive_tokens(name: str) -> list[str]:
    """The words of a place name that actually identify it."""
    words = re.findall(r"[a-z]+", name.casefold())
    return [w for w in words if len(w) >= MIN_TOKEN_LENGTH and w not in GENERIC_PLACE_WORDS]


def clock(t_s: float) -> str:
    total = int(t_s)
    hours, rest = divmod(total, 3600)
    return f"{hours}:{rest // 60:02d}:{rest % 60:02d}" if hours else f"{rest // 60}:{rest % 60:02d}"


def _all_within(tokens: list[str], texts: list[tuple[float, str]], source: str) -> Mention | None:
    """The first moment every one of ``tokens`` occurs, the rest within ``MENTION_SPAN_S`` of it."""
    patterns = [re.compile(rf"\b{re.escape(t)}\b") for t in tokens]
    times = [[t for t, text in texts if pattern.search(text)] for pattern in patterns]
    for t0 in times[0]:
        if all(any(abs(t - t0) <= MENTION_SPAN_S for t in others) for others in times[1:]):
            return Mention(source, t0, " ".join(tokens))
    return None


def find_mention(name: str, transcript: list[TranscriptSegment], ocr_items: list[DetectedItem]) -> Mention | None:
    """Where the programme names this place. A name with several distinctive words needs all of them
    together: "Henry" alone does not mean the Henry Ford Museum. If all it has is a big city or a country, the
    whole name must be there."""
    tokens = distinctive_tokens(name)
    if not tokens:
        return None
    if BROAD_PLACES.issuperset(tokens):
        tokens = [" ".join(re.findall(r"[a-z]+", name.casefold()))]
    speech = [(segment.start_s, segment.text.casefold()) for segment in transcript]
    on_screen = [(item.appearances[0].start_s, item.label.casefold()) for item in ocr_items if item.appearances]
    return _all_within(tokens, speech, "speech") or _all_within(tokens, on_screen, "on-screen text")


def corroborate_locations(
    items: list[DetectedItem],
    transcript: list[TranscriptSegment],
    ocr_items: list[DetectedItem],
    *,
    alone_min: float = LANDMARK_ALONE_MIN,
) -> tuple[list[DetectedItem], list[str]]:
    """Check each landmark match; returns the items to keep and any notices."""
    kept: list[DetectedItem] = []
    dropped: list[DetectedItem] = []
    for item in items:
        if item.finding_type is not FindingType.LOCATION or item.attributes.get("detector") != "landmark":
            kept.append(item)
            continue
        mention = find_mention(item.label, transcript, ocr_items)
        if mention is not None:
            item.attributes["corroboration"] = f"{mention.source} at {clock(mention.t_s)}"
            item.evidence.append(Evidence(kind="corroboration", detail=(
                f"The place is named in the {mention.source} at {clock(mention.t_s)} (\"{mention.word}\")")))
            kept.append(item)
        elif item.confidence >= alone_min:
            item.attributes["corroboration"] = "none: Google's match alone"
            item.evidence.append(Evidence(kind="corroboration", detail=(
                "Nothing in the speech or on-screen text names this place; Google's match is the only evidence")))
            kept.append(item)
        else:
            dropped.append(item)
    notices = []
    if dropped:
        names = "; ".join(f"{d.label} ({d.confidence:.2f})" for d in sorted(dropped, key=lambda d: -d.confidence))
        notices.append(
            f"{len(dropped)} possible location(s) were not reported: Google matched them below {alone_min:.2f} "
            f"confidence and nothing in the speech or on-screen text names them: {names}.")
    return kept, notices
