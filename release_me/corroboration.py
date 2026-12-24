"""Corroborating Google's landmark matches against what the programme itself says and shows.

Landmark detection on its own is noisy: on a programme set in the Cotswolds it also suggested a bridge in
Iowa, a museum in Michigan and a square in Buenos Aires. A real location is usually named in the speech or
on screen. So each landmark is checked against the transcript and the on-screen text:

* named in the speech or on screen: kept, with the quote and time as evidence;
* not named, but Google is fairly sure (``LANDMARK_ALONE_MIN``): kept, labelled as Google's match alone;
* not named and below that, or far from every place that is named: kept, but marked as a weak match, which a
  project lists only if its settings ask for everything (``listing.py``).

A place is only ever a suggestion. Each one is worded that way and carries its own score (``suggestion``).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from .listing import WEAK_PLACE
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

# Cities, counties and countries: places so big that naming one says nothing about which landmark is in the
# picture. "Minchinhampton" supports Minchinhampton Market House; "London" once supported both London Bridge and
# the Tower of London for one shot.
BROAD_PLACES = frozenset({
    "london", "birmingham", "manchester", "liverpool", "leeds", "sheffield", "bristol", "newcastle", "nottingham",
    "leicester", "edinburgh", "glasgow", "cardiff", "belfast", "dublin", "england", "scotland", "wales", "ireland",
    "britain", "british", "united", "kingdom", "europe", "paris", "berlin", "madrid", "rome", "amsterdam", "york",
    "angeles", "sydney", "melbourne", "australia", "america", "states", "france", "germany", "spain", "italy",
    "bedfordshire", "berkshire", "buckinghamshire", "cambridgeshire", "cheshire", "cornwall", "cumbria", "derbyshire",
    "devon", "dorset", "durham", "essex", "gloucestershire", "hampshire", "herefordshire", "hertfordshire", "kent",
    "lancashire", "leicestershire", "lincolnshire", "norfolk", "northamptonshire", "northumberland",
    "nottinghamshire", "oxfordshire", "rutland", "shropshire", "somerset", "staffordshire", "suffolk", "surrey",
    "sussex", "warwickshire", "wiltshire", "worcestershire", "yorkshire",
})
EARTH_RADIUS_KM = 6371.0
SAME_PLACE_KM = 2.0  # one view often matches a beach, the village behind it and the island in front of it
# A match nothing supports, this far from every place the programme does name, is taken to be a lookalike.
FAR_AWAY_KM = 100.0
MAX_NAMES_IN_LABEL = 2
NAME_JOIN = " / "  # between the names of neighbouring places matched to one view
SUGGESTED = "Possibly "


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


def distance_km(a: DetectedItem, b: DetectedItem) -> float | None:
    """Great-circle distance (haversine formula) between two places, if both have coordinates."""
    try:
        lat1, lng1, lat2, lng2 = (math.radians(float(i.attributes[k])) for i in (a, b) for k in ("lat", "lng"))
    except (KeyError, ValueError):
        return None
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(h)))


def scored(label: str, confidence: float) -> str:
    return f"{label} ({round(confidence * 100)}%)"


def scored_names(item: DetectedItem) -> str:
    """The name or names of a place, each with its own score."""
    return item.attributes.get("suggested", scored(item.label, item.confidence))


def suggestion(item: DetectedItem) -> str:
    """How a place is worded in the report: "Possibly Marazion Beach (55%) or St Michael's Mount (53%)"."""
    return SUGGESTED + scored_names(item)


def _supported(item: DetectedItem) -> bool:
    return not item.attributes.get("corroboration", "").startswith("none")


def _weak(item: DetectedItem, why: str) -> DetectedItem:
    item.attributes.update(corroboration="none: weak match", **{WEAK_PLACE: "yes"})
    item.evidence.append(Evidence(kind="corroboration", detail=f"Probably wrong: {why}."))
    return item


def is_weak(item: DetectedItem) -> bool:
    return WEAK_PLACE in item.attributes


def _same_view(a: DetectedItem, b: DetectedItem) -> bool:
    apart = distance_km(a, b)
    return (apart is not None and apart <= SAME_PLACE_KM
            and not {x.t_s for x in a.boxes}.isdisjoint(x.t_s for x in b.boxes))


def join_same_view(places: list[DetectedItem]) -> list[DetectedItem]:
    """One finding for each view, however many neighbouring places it was matched to. A name the programme
    itself uses leads."""
    kept: list[DetectedItem] = []
    names: dict[int, list[DetectedItem]] = {}
    for item in sorted(places, key=lambda i: (not _supported(i), -i.confidence)):
        home = next((k for k in kept if _same_view(k, item)), None)
        if home is None:
            kept.append(item)
            names[id(item)] = [item]
            continue
        names[id(home)].append(item)
        times = {b.t_s for b in home.boxes}
        home.boxes = sorted([*home.boxes, *(b for b in item.boxes if b.t_s not in times)], key=lambda b: b.t_s)
        ranges = {(a.start_s, a.end_s): a for a in (*home.appearances, *item.appearances)}
        home.appearances = [ranges[k] for k in sorted(ranges)]
    for home in kept:
        matched = names[id(home)]
        if len(matched) == 1:
            continue
        others = "; ".join(scored(i.label, i.confidence) for i in matched[1:])
        home.evidence.append(Evidence(kind="landmark_model", detail=f"The same view was also matched to: {others}"))
        lead: list[DetectedItem] = []
        for item in matched:
            if (_supported(item) or item is home) and not any(
                    item.label.casefold() in shown.label.casefold() for shown in lead):
                lead.append(item)
        lead = lead[:MAX_NAMES_IN_LABEL]
        home.attributes["suggested"] = " or ".join(scored(i.label, i.confidence) for i in lead)
        home.label = NAME_JOIN.join(i.label for i in lead)
    return kept


def corroborate_locations(
    items: list[DetectedItem],
    transcript: list[TranscriptSegment],
    ocr_items: list[DetectedItem],
    *,
    alone_min: float = LANDMARK_ALONE_MIN,
) -> list[DetectedItem]:
    """Check each landmark match. Returns every item, the weak ones last and marked."""
    kept: list[DetectedItem] = []
    weak: list[DetectedItem] = []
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
            weak.append(_weak(item, f"Google matched it below {alone_min:.0%} confidence and nothing in the speech or "
                                    "on-screen text names it"))
    places = [i for i in kept if i.attributes.get("detector") == "landmark"]
    named = [i for i in places if _supported(i)]
    far = []
    for item in places:
        distances = [d for n in named if (d := distance_km(item, n)) is not None]
        if not _supported(item) and distances and min(distances) > FAR_AWAY_KM:
            far.append(item)
    joined = join_same_view([i for i in places if i not in far])
    kept = [i for i in kept if i not in places or i in joined]
    weak += [_weak(item, f"nothing in the speech or on-screen text names it, and it is more than {FAR_AWAY_KM:.0f} km "
                         "from every matched place the programme does name") for item in far]
    return kept + sorted(weak, key=lambda i: -i.confidence)
