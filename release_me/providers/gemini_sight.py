"""Logos, places and pictures on walls, found by Gemini so that customer frames can stay in the EU.

Cloud Vision offers those three only on its global address (docs/GOOGLE.md). Gemini runs in the EU multi-region
and is asked once about each frame for all three. Its answer is handed back in the shape of a Cloud Vision
answer, so the rules already applied to Vision (reading a logo's lettering, grouping views of one picture,
checking a place against what is said) apply to it unchanged.

``EuropeanSight`` fails closed: text reading goes to Vision's EU address, those three go to Gemini, and anything
else, such as the search for online copies, is refused.

Request and reply (two Google sources agree on the box format):
https://docs.cloud.google.com/gemini/platform/models/bounding-box-detection and
https://ai.google.dev/gemini-api/docs/image-understanding give boxes as ``[ymin, xmin, ymax, xmax]`` on a
0-1000 scale. ``inlineData``, ``responseSchema`` and ``thinkingConfig.thinkingLevel`` follow Google's API
reference and its Python SDK (google-genai, ``types.py``).
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import threading
from collections.abc import Iterable, Iterator
from typing import Any

from PIL import Image

from .google_api import EU_VISION_FEATURES, GoogleApiClient, GoogleApiError, in_parallel
from .vertex import Usage, reply_parts

PICTURE_MODEL_ENV = "RELEASE_ME_PICTURE_MODEL"
SIGHT_FEATURES = frozenset({"LOGO_DETECTION", "LANDMARK_DETECTION", "OBJECT_LOCALIZATION"})
BOX_SCALE = 1000
THINKING_LEVEL = "LOW"  # the lowest Gemini 4 Hydrogen offers: finding things needs little reasoning

PROMPT = """You are checking one still frame from a television programme for rights clearance.
Report only what can actually be seen in this frame. Never guess: an empty list is a good answer.
Do not identify, name or describe any person.

logos: every company logo, product brand name and business sign with a name on it, wherever it is (objects,
packaging, clothing, vehicles, buildings, screens). "name" is the brand or business. Leave out ordinary words,
road names, flags, subtitles and captions added over the picture.
characters: famous cartoon, film or game characters and brand mascots, for example on a toy, mug or poster.
places: a landmark or named place, only if something distinctive in the frame shows which one it is.
pictures: framed pictures, paintings, prints, posters, photographs and murals that are part of the scene.
Windows, mirrors and the frame as a whole are not pictures.

"confidence" is how sure you are, from 0 to 1. "box_2d" is [ymin, xmin, ymax, xmax] normalized to 0-1000."""


def _listing(*, named: bool, boxed: bool) -> dict[str, Any]:
    properties: dict[str, Any] = {"confidence": {"type": "NUMBER"}}
    if named:
        properties["name"] = {"type": "STRING"}
    if boxed:
        properties["box_2d"] = {"type": "ARRAY", "items": {"type": "INTEGER"}}
    return {"type": "ARRAY", "items": {"type": "OBJECT", "required": sorted(properties), "properties": properties}}


SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "required": ["logos", "characters", "places", "pictures"],
    "properties": {"logos": _listing(named=True, boxed=True), "characters": _listing(named=True, boxed=True),
                   "places": _listing(named=True, boxed=False), "pictures": _listing(named=False, boxed=True)},
}


def _entries(seen: dict[str, Any], key: str) -> list[dict[str, Any]]:
    value = seen.get(key)
    return [e for e in value if isinstance(e, dict)] if isinstance(value, list) else []


def _score(entry: dict[str, Any]) -> float:
    value = entry.get("confidence")
    return min(1.0, max(0.0, float(value))) if isinstance(value, int | float) else 0.0


def _corners(entry: dict[str, Any], width: int, height: int) -> list[dict[str, float]]:
    """The box as Vision writes one, scaled to ``width`` by ``height``; empty when there is no usable box."""
    box = entry.get("box_2d")
    if not (isinstance(box, list) and len(box) == 4 and all(isinstance(v, int | float) for v in box)):
        return []
    y0, x0, y1, x1 = (min(BOX_SCALE, max(0, v)) / BOX_SCALE for v in box)
    if x1 <= x0 or y1 <= y0:
        return []
    return [{"x": x * width, "y": y * height} for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]


def _named(entries: list[dict[str, Any]], width: int, height: int) -> list[dict[str, Any]]:
    found = []
    for entry in entries:
        name = str(entry.get("name", "")).strip()
        if name:
            corners = _corners(entry, width, height)
            found.append({"description": name, "score": _score(entry),
                          **({"boundingPoly": {"vertices": corners}} if corners else {})})
    return found


def as_vision(seen: dict[str, Any], feature: str, width: int, height: int) -> dict[str, Any]:
    """Gemini's answer for one frame, as the reply Cloud Vision would give for ``feature``."""
    if feature == "LOGO_DETECTION":
        return {"logoAnnotations": _named(_entries(seen, "logos"), width, height),
                "trademarkAnnotations": _named(_entries(seen, "characters"), width, height)}
    if feature == "LANDMARK_DETECTION":
        return {"landmarkAnnotations": _named(_entries(seen, "places"), width, height)}
    pictures = []
    for entry in _entries(seen, "pictures"):
        corners = _corners(entry, 1, 1)  # Vision gives these as fractions of the picture
        if corners:
            pictures.append({"name": "Picture frame", "score": _score(entry),
                             "boundingPoly": {"normalizedVertices": corners}})
    return {"localizedObjectAnnotations": pictures}


class EuropeanSight:
    """Answers the analysers' Cloud Vision requests without leaving the EU (see the module note)."""

    source = "Gemini"
    logo_measure = place_measure = "the model's own confidence"

    def __init__(self, vision: GoogleApiClient, gemini: GoogleApiClient, url: str) -> None:
        self._vision = vision
        self._gemini = gemini
        self._url = url
        self._lock = threading.Lock()
        self._seen: dict[str, dict[str, Any]] = {}
        self.usage = Usage()

    def __repr__(self) -> str:
        return "EuropeanSight(credentials=<hidden>)"

    def begin_scan(self) -> None:
        """Forget the last programme: its answers and what it used."""
        with self._lock:
            self._seen, self.usage = {}, Usage()

    def vision_url(self, feature: str) -> str:
        if feature in SIGHT_FEATURES:
            return f"gemini:{feature}"  # a label only: ``post_json`` routes by the request itself
        if feature in EU_VISION_FEATURES:
            return self._vision.vision_url(feature)
        raise GoogleApiError(f"{feature} is offered by Google only outside Europe")

    def post_json(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        requests = payload["requests"]
        feature = requests[0]["features"][0]["type"]
        if feature in SIGHT_FEATURES:
            return {"responses": [self._answer(r["image"]["content"], feature) for r in requests]}
        return self._vision.post_json(self.vision_url(feature), payload)  # the EU address, or refused

    def post_many(self, url: str, payloads: Iterable[dict[str, Any]], workers: int | None = None
                  ) -> Iterator[dict[str, Any] | GoogleApiError]:
        return in_parallel(lambda payload: self.post_json(url, payload), payloads, workers)

    def _answer(self, content: str, feature: str) -> dict[str, Any]:
        try:
            seen = self._see(content)
        except GoogleApiError as exc:
            return {"error": {"message": str(exc)}}  # the analyser reports this frame as not checked
        with Image.open(io.BytesIO(base64.b64decode(content))) as picture:
            width, height = picture.size
        return as_vision(seen, feature, width, height)

    def _see(self, content: str) -> dict[str, Any]:
        """What Gemini finds in one picture. Each distinct picture is asked about, and paid for, once."""
        key = hashlib.sha256(content.encode("ascii")).hexdigest()
        with self._lock:
            if key in self._seen:
                return self._seen[key]
        reply = self._gemini.post_json(self._url, {
            "contents": [{"role": "user", "parts": [
                {"inlineData": {"mimeType": "image/jpeg", "data": content}}, {"text": PROMPT}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseSchema": SCHEMA,
                                 "thinkingConfig": {"thinkingLevel": THINKING_LEVEL}}})
        with self._lock:
            self.usage.add(reply)
        try:
            seen = json.loads("".join(reply_parts(reply)))
        except ValueError:
            seen = None
        if not isinstance(seen, dict):
            raise GoogleApiError("Gemini's answer could not be read")
        with self._lock:
            self._seen[key] = seen
        return seen
