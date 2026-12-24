"""Brand imagery that carries no name: characters and symbols that are trade marks (HSE-07).

The logo service reads logos. It does not report a cartoon character or a mascot, but Google's web answer for a
picture does name one: a plain three-circle mouse silhouette, drawn for a test, came back as "Mickey Mouse" and
"Disney logo". This module decides which of those names are trade marks to flag.

Only names in ``CHARACTERS`` count, or a brand that Google names together with "<brand> logo". Everything else in a
web answer ("Room", "Tree") is ignored. The sources for each owner are in docs/BRANDS.md.
"""

from __future__ import annotations

import re
from typing import Any

from .models import DetectedItem

# Google says these scores are not normalised between images, so this only drops the weakest guesses.
MIN_ENTITY_SCORE = 0.5
TRADEMARK_LABEL = "Trade mark: "

CHARACTERS: dict[str, tuple[str, str]] = {name.casefold(): (name, owner) for name, owner in (
    ("Mickey Mouse", "Disney"), ("Minnie Mouse", "Disney"), ("Donald Duck", "Disney"),
    ("Winnie-the-Pooh", "Disney"), ("Winnie the Pooh", "Disney"),
    ("Bugs Bunny", "Warner Bros."), ("Superman", "DC / Warner Bros."), ("Batman", "DC / Warner Bros."),
    ("Spider-Man", "Marvel"), ("Hello Kitty", "Sanrio"),
    ("Pikachu", "Nintendo / The Pokémon Company"), ("Pokémon", "Nintendo / The Pokémon Company"),
    ("Mario", "Nintendo"), ("Super Mario", "Nintendo"),
    ("Michelin Man", "Michelin"), ("Bibendum", "Michelin"), ("Tony the Tiger", "Kellogg's"),
    ("Ronald McDonald", "McDonald's"), ("Colonel Sanders", "KFC"), ("Green Giant", "B&G Foods"),
    ("Peppa Pig", "Hasbro"), ("SpongeBob SquarePants", "Paramount"), ("Star Wars", "Disney"),
    ("Energizer Bunny", "Energizer"), ("Guinness", "Diageo"), ("Guinness Toucan", "Diageo"),
)}
_BRAND_LOGO = re.compile(r"^(?P<brand>.{2,40}?) logo$", re.I)


def merge_marks(items: list[DetectedItem]) -> list[DetectedItem]:
    """One finding per trade mark, however many stages recognised it."""
    merged: list[DetectedItem] = []
    first: dict[str, DetectedItem] = {}
    for item in items:
        if item.attributes.get("brand_kind") != "trademark":
            merged.append(item)
        elif (kept := first.get(item.label)) is None:
            first[item.label] = item
            merged.append(item)
        else:
            kept.appearances = sorted([*kept.appearances, *item.appearances], key=lambda a: a.start_s)
            kept.boxes = [*kept.boxes, *item.boxes]
            kept.confidence = max(kept.confidence, item.confidence)
    return merged


def character_mark(name: str) -> str:
    """A recognised character or mascot with its owner, where known: "Mickey Mouse (Disney)"."""
    if name.casefold() in CHARACTERS:
        shown, owner = CHARACTERS[name.casefold()]
        return f"{shown} ({owner})"
    return name


def trademark_in(web: dict[str, Any]) -> tuple[str, float] | None:
    """The trade mark a ``webDetection`` answer names, as "Mickey Mouse (Disney)", with Google's score."""
    entities = sorted(((float(e.get("score", 0.0)), str(e["description"]).strip())
                       for e in web.get("webEntities", []) if e.get("description")), reverse=True)
    likely = [(score, name) for score, name in entities if score >= MIN_ENTITY_SCORE]
    for score, name in likely:
        if name.casefold() in CHARACTERS:
            return character_mark(name), score
    for score, name in likely:
        if (match := _BRAND_LOGO.match(name)) and match["brand"].casefold() in {n.casefold() for _, n in likely}:
            return match["brand"], score  # Google names the brand itself as well as its logo
    return None
