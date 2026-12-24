"""Google Cloud Vision adapters: logos, locations, artwork/archive provenance and on-screen text.

Facts used here were read from live replies (recorded in ``tests/fixtures/vision_*.json``),
not assumed:

* ``POST https://vision.googleapis.com/v1/images:annotate`` takes ``{"requests": [{"image":
  {"content": <base64>}, "features": [{"type": ...}]}]}`` and returns ``{"responses": [...]}``
  in the same order. At most 16 images per request: 16 was accepted and 17 was rejected with
  ``400 Too many images per request``.
* Bounding polygons give pixel coordinates in the image that was sent, and **leave out any
  coordinate that is 0**: ``{}`` is the point (0, 0) and ``{"x": 640}`` is (640, 0).
* ``webEntities`` can lack a ``description``. ``pagesWithMatchingImages`` is absent when there
  are no matching pages. An image with nothing to report comes back as ``{}``.
* ``TEXT_DETECTION`` returns ``fullTextAnnotation`` (pages, blocks, paragraphs, words,
  symbols) and, in the replies recorded, **no confidence value**.

Every frame passed in has already had the faces of anyone not confirmed adult blacked out
(``masking.mask_frames``). The adapters never see the original frame.

Appearances. A detection in one analysed frame is taken to last until the next analysed frame,
at most ``COVERAGE_INTERVAL_S`` (10 s) later, because near-identical frames were removed
before analysis, or until the picture is known to have changed (``Frame.until_s``) if that is sooner.
That can over-state how long something was held (it errs towards flagging
undue prominence), never under-state it; the last frame of a run is a single moment.
"""

from __future__ import annotations

import base64
import io
import math
import re
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from PIL import Image, ImageStat

from ..clock import Word
from ..keyframes import COVERAGE_INTERVAL_S
from ..models import Box, DetectedItem, Evidence, FindingType, Frame, TimeRange
from ..signs import COMMON_WORDS
from ..trademarks import TRADEMARK_LABEL, character_mark, trademark_in
from .google_api import GoogleApiClient, GoogleApiError

MAX_IMAGES_PER_REQUEST = 16
# Google documents a 10 MB request limit; base64 adds a third, so stay well under it.
MAX_REQUEST_IMAGE_BYTES = 7 * 1024 * 1024
OCR_CONFIDENCE_NOT_REPORTED = 0.85  # a fixed, labelled value: Vision reports none for TEXT_DETECTION
MAX_WEB_EVIDENCE = 5


@dataclass(frozen=True)
class Hit:
    """One analysed frame and Google's reply for it."""

    position: int  # index in the list of frames given to the provider
    frame: Frame
    size: tuple[int, int]  # width, height of the picture that was sent
    reply: dict[str, Any]


def page_reader(client: GoogleApiClient) -> Callable[[bytes], str]:
    """Reads one picture of a document, handwriting included (``DOCUMENT_TEXT_DETECTION``)."""
    def read(picture: bytes) -> str:
        [answer] = client.post_json(client.vision_url("DOCUMENT_TEXT_DETECTION"), {"requests": [{
            "image": {"content": base64.b64encode(picture).decode("ascii")},
            "features": [{"type": "DOCUMENT_TEXT_DETECTION"}],
            "imageContext": {"languageHints": ["en"]}}]})["responses"]
        if "error" in answer:
            raise GoogleApiError("Google could not read this page")
        return str(answer.get("fullTextAnnotation", {}).get("text", ""))
    return read


def word_reader(client: GoogleApiClient) -> Callable[[bytes], tuple[list[Word], float]]:
    """Reads one picture and says where each word is: (words, width over height)."""
    def read(picture: bytes) -> tuple[list[Word], float]:
        with Image.open(io.BytesIO(picture)) as opened:
            width, height = opened.size
        [answer] = client.post_json(client.vision_url("TEXT_DETECTION"), {"requests": [{
            "image": {"content": base64.b64encode(picture).decode("ascii")},
            "features": [{"type": "TEXT_DETECTION"}]}]})["responses"]
        if "error" in answer:
            raise GoogleApiError("Google could not read this picture")
        words = []
        for found in answer.get("textAnnotations", [])[1:]:  # the first one is the whole text
            corners = found.get("boundingPoly", {}).get("vertices", [])
            xs, ys = [c.get("x", 0) / width for c in corners], [c.get("y", 0) / height for c in corners]
            if xs and found.get("description"):
                words.append(Word(str(found["description"]), min(xs), min(ys), max(xs), max(ys)))
        return words, width / height
    return read


def appearance_ranges(positions: list[int], frames: list[Frame]) -> list[TimeRange]:
    """Merge detections in consecutive analysed frames into runs; see the module note."""
    ranges: list[TimeRange] = []
    ordered = sorted(set(positions))
    i = 0
    while i < len(ordered):
        j = i
        while j + 1 < len(ordered) and ordered[j + 1] == ordered[j] + 1:
            j += 1
        start = frames[ordered[i]].timestamp_s
        last = frames[ordered[j]].timestamp_s
        following = ordered[j] + 1
        end = min(frames[following].timestamp_s, last + COVERAGE_INTERVAL_S) if following < len(frames) else last
        until = frames[ordered[j]].until_s
        if until is not None:  # the picture is known to have changed by then
            end = min(end, max(until, last))
        ranges.append(TimeRange(start_s=start, end_s=max(end, last)))
        i = j + 1
    return ranges


def box_from_poly(poly: dict[str, Any], size: tuple[int, int], t_s: float) -> Box | None:
    """A normalised box from Vision's pixel vertices (missing coordinates are 0)."""
    vertices = poly.get("vertices") or poly.get("normalizedVertices") or []
    if not vertices:
        return None
    width, height = size
    xs = [float(v.get("x", 0)) for v in vertices]
    ys = [float(v.get("y", 0)) for v in vertices]
    x0, x1 = max(0.0, min(xs)) / width, min(float(width), max(xs)) / width
    y0, y1 = max(0.0, min(ys)) / height, min(float(height), max(ys)) / height
    if x1 <= x0 or y1 <= y0:
        return None
    return Box(t_s=t_s, x=round(x0, 4), y=round(y0, 4), w=round(x1 - x0, 4), h=round(y1 - y0, 4))


def _batches(frames: list[Frame]) -> Iterator[list[tuple[int, Frame, bytes, tuple[int, int]]]]:
    batch: list[tuple[int, Frame, bytes, tuple[int, int]]] = []
    total = 0
    for position, frame in enumerate(frames):
        data = Path(frame.path).read_bytes()
        with Image.open(frame.path) as image:
            size = image.size
        if batch and (len(batch) >= MAX_IMAGES_PER_REQUEST or total + len(data) > MAX_REQUEST_IMAGE_BYTES):
            yield batch
            batch, total = [], 0
        batch.append((position, frame, data, size))
        total += len(data)
    if batch:
        yield batch


class VisionClient(Protocol):
    """What an analyser needs from whoever answers its requests (``GoogleApiClient`` or ``EuropeanSight``)."""

    source: str
    logo_measure: str
    place_measure: str

    def vision_url(self, feature: str) -> str: ...

    def post_json(self, url: str, payload: dict[str, Any]) -> dict[str, Any]: ...

    def post_many(self, url: str, payloads: Iterable[dict[str, Any]]
                  ) -> Iterator[dict[str, Any] | GoogleApiError]: ...


class _VisionProvider:
    """One Vision feature applied to the analysed frames."""

    sends_images = True  # the pipeline masks faces before calling anything that sets this
    name: str
    price_key: str
    feature: str
    stage: str  # shown in notices, e.g. "Logo detection"

    def __init__(self, client: VisionClient) -> None:
        self._client = client
        self.notices: list[str] = []
        self.extra_units: dict[str, int] = {}  # paid follow-up calls made while parsing, by price key

    def parse(self, hits: list[Hit], frames: list[Frame]) -> list[DetectedItem]:
        raise NotImplementedError

    def analyse(self, frames: list[Frame]) -> list[DetectedItem]:
        self.notices, self.extra_units = [], {}
        hits: list[Hit] = []
        failed: list[tuple[float, str]] = []  # (time in the programme, what Google said)
        sent: deque[list[tuple[int, Frame, bytes, tuple[int, int]]]] = deque()

        def payloads() -> Iterator[dict[str, Any]]:
            for batch in _batches(frames):
                sent.append(batch)
                yield self._payload([data for _, _, data, _ in batch])

        for answer in self._client.post_many(self._client.vision_url(self.feature), payloads()):
            batch = sent.popleft()
            replies = [] if isinstance(answer, GoogleApiError) else answer.get("responses", [])
            if len(replies) != len(batch):
                problem = (str(answer) if isinstance(answer, GoogleApiError)
                           else f"Google answered {len(replies)} of {len(batch)} images")
                failed += [(frame.timestamp_s, problem) for _, frame, _, _ in batch]
                continue
            for (position, frame, _data, size), reply in zip(batch, replies, strict=True):
                if "error" in reply:
                    # Google sometimes cannot decode a file it should be able to read; once re-saved
                    # cleanly it often can. One retry, then it is reported as not checked.
                    problem = str(reply["error"].get("message", "unspecified error"))[:200]
                    retried = self._retry_reencoded(frame)
                    if retried is None or "error" in retried:
                        failed.append((frame.timestamp_s, problem))
                        continue
                    reply = retried
                hits.append(Hit(position, frame, size, reply))
        if failed:
            self.notices.append(f"{self.stage}: Google could not analyse {len(failed)} of {len(frames)} frames "
                                f"({failed[0][1]}) at {_clock_list([t for t, _ in failed])}; "
                                "those frames were NOT checked.")
        return self.parse(hits, frames)

    def _payload(self, images: list[bytes], feature: str | None = None) -> dict[str, Any]:
        return {"requests": [{"image": {"content": base64.b64encode(data).decode("ascii")},
                              "features": [{"type": feature or self.feature}]} for data in images]}

    def _call(self, images: list[bytes], feature: str | None = None) -> list[dict[str, Any]]:
        url = self._client.vision_url(feature or self.feature)
        return self._client.post_json(url, self._payload(images, feature)).get("responses", [])

    def _retry_reencoded(self, frame: Frame) -> dict[str, Any] | None:
        try:
            with Image.open(frame.path) as image:
                buffer = io.BytesIO()
                image.convert("RGB").save(buffer, "JPEG", quality=90)
            replies = self._call([buffer.getvalue()])
        except (OSError, GoogleApiError):
            return None
        return replies[0] if len(replies) == 1 else None


def _clock(t_s: float) -> str:
    total = int(t_s)
    hours, rest = divmod(total, 3600)
    return f"{hours}:{rest // 60:02d}:{rest % 60:02d}" if hours else f"{rest // 60}:{rest % 60:02d}"


def _clock_list(times: list[float], limit: int = 6) -> str:
    shown = ", ".join(_clock(t) for t in sorted(times)[:limit])
    return shown + (f" and {len(times) - limit} more" if len(times) > limit else "")


_FLAG = re.compile(r"\b(flag|union jack)\b", re.I)
# On four test programmes every logo scored 0.80 or more was named correctly, and below that about half
# were wrong (a jar of Vegemite was "Marmite", 0.73; a blur was "HNI Corporation", 0.77).
LOGO_SURE_SCORE = 0.80
MIN_NAME_CHARS = 4
CHARACTER_MIN_SCORE = 0.5
_COMMON_NAME_WORDS = frozenset({"radio", "company", "corporation", "group", "international", "national", "center",
                                "centre", "club", "store", "television", "news", "party"})
NAME_LIKENESS = 0.85
MISREAD_LIKENESS = 0.75  # one wrong letter in six is 0.83; Marmite against "GEMITE" is 0.62
MAX_INITIALS = 2
SAME_SPOT_IOU = 0.5
CROP_MARGIN = 0.25
MIN_CROP_PX = 200


@dataclass
class _Logo:
    label: str
    mid: str
    positions: list[int] = field(default_factory=list)
    boxes: list[Box] = field(default_factory=list)
    score: float = 0.0
    best: tuple[str, Box] | None = None  # frame path and box of the highest score
    also: list[str] = field(default_factory=list)
    lettering: str = ""
    name_confirmed: bool = False


def _iou(a: Box, b: Box) -> float:
    w = min(a.x + a.w, b.x + b.w) - max(a.x, b.x)
    h = min(a.y + a.h, b.y + b.h) - max(a.y, b.y)
    if w <= 0 or h <= 0:
        return 0.0
    return w * h / (a.w * a.h + b.w * b.h - w * h)


def merge_same_spot(logos: list[_Logo]) -> list[_Logo]:
    """One sign given two names ("BBC" and "BBC Radio 1") is one logo, under the name seen more often."""
    kept: list[_Logo] = []
    for logo in sorted(logos, key=lambda e: (-len(e.boxes), -e.score)):
        home = None
        for other in kept:
            by_time: dict[float, list[Box]] = {}
            for box in other.boxes:
                by_time.setdefault(box.t_s, []).append(box)
            shared = sum(any(_iou(b, o) >= SAME_SPOT_IOU for o in by_time.get(b.t_s, [])) for b in logo.boxes)
            if logo.boxes and shared * 2 >= len(logo.boxes):
                home = other
                break
        if home is None:
            kept.append(logo)
            continue
        times = {b.t_s for b in home.boxes}
        home.positions += logo.positions
        home.boxes += [b for b in logo.boxes if b.t_s not in times]
        home.also.append(logo.label)
        if logo.score > home.score:
            home.score, home.best = logo.score, logo.best
    return kept


def name_is_written(name: str, lettering: str) -> bool:
    """Is a distinctive word of ``name`` among the words read on the logo (allowing a misread letter)?

    A number in the name must be read exactly: "BBC Radio 2" is not confirmed by a "BBC Radio 1Xtra" sign.
    """
    words = re.findall(r"[a-z0-9]+", lettering.casefold())
    tokens = re.findall(r"[a-z0-9]+", name.casefold())
    if any(t.isdigit() and t not in words for t in tokens):
        return False
    return any(SequenceMatcher(None, token, word).ratio() >= NAME_LIKENESS
               for token in tokens if len(token) >= MIN_NAME_CHARS and token not in _COMMON_NAME_WORDS
               for word in words)


def lettering_disagrees(name: str, lettering: str) -> bool:
    """Does the logo plainly say something other than ``name``?

    Only distinctive words count: no lettering, or a word like "radio", proves nothing. Neither does a slightly
    misread name ("BARLEY" for Harley). One or two letters disagree only when no word of the name starts with the
    first of them: "HH" fits Helly Hansen, but a whisky label read as "B" is not LOS40. The start of a word fits
    too (the Citibank tower reads "citi"), but confirms nothing: "Scan for more" is not a Barcode Scanner logo.
    """
    if name_is_written(name, lettering):
        return False
    letters = re.sub(r"[^a-z0-9]", "", lettering.casefold())
    if letters.isascii() and letters.isalpha() and len(letters) <= MAX_INITIALS:
        return not any(token.startswith(letters[0]) for token in re.findall(r"[a-z0-9]+", name.casefold()))
    words = [w for w in re.findall(r"[a-z0-9]+", lettering.casefold()) if w not in _COMMON_NAME_WORDS]
    if not any(len(w) >= MIN_NAME_CHARS and w.isalpha() for w in words):
        return False
    return not any(SequenceMatcher(None, token, word).ratio() >= MISREAD_LIKENESS
                   or (len(word) >= MIN_NAME_CHARS and token.startswith(word))
                   for token in re.findall(r"[a-z0-9]+", name.casefold()) if token not in _COMMON_NAME_WORDS
                   for word in words)


def shown_name(name: str, lettering: str, score: float) -> str:
    """The name to report. If the match is weak and only part of the name was read, the part read leads.

    The BOSS shop in a street was called "Boss Audio" at 0.55: the word on the sign is certain, the company is not.
    """
    if score >= LOGO_SURE_SCORE:
        return name
    parts = [w for w in re.findall(r"\w+", name) if w.casefold() not in _COMMON_NAME_WORDS]
    read = [w for w in parts if name_is_written(w, lettering)]
    return f"{' '.join(read)} (possibly {name})" if read and len(read) < len(parts) else name


def join_known(unclear: list[_Logo], named: list[_Logo]) -> list[_Logo]:
    """Give an unclear logo to the named one whose words are written on it. Returns those still unclear."""
    left = []
    for logo in unclear:
        words = [w for w in re.findall(r"[a-z0-9]+", logo.lettering.casefold()) if w not in COMMON_WORDS]
        home = next((n for n in named if any(name_is_written(w, f"{n.label} {n.lettering}") for w in words)), None)
        if home is None:
            left.append(logo)
            continue
        home.positions += logo.positions
        home.boxes += logo.boxes
    return left


def _plain_text(reply: dict[str, Any]) -> str:
    return " ".join(str((reply.get("fullTextAnnotation") or {}).get("text", "")).split())[:60]


def crop_jpeg(path: str, box: Box) -> bytes:
    """The box with a margin, enlarged if it is small, as a JPEG."""
    with Image.open(path) as source:
        image = source.convert("RGB")
    width, height = image.size
    mx, my = box.w * CROP_MARGIN, box.h * CROP_MARGIN
    crop = image.crop((round(max(0.0, box.x - mx) * width), round(max(0.0, box.y - my) * height),
                       round(min(1.0, box.x + box.w + mx) * width), round(min(1.0, box.y + box.h + my) * height)))
    scale = MIN_CROP_PX / max(1, min(crop.size))
    if scale > 1:
        crop = crop.resize((round(crop.width * scale), round(crop.height * scale)), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    crop.save(buffer, "JPEG", quality=92)
    return buffer.getvalue()


class GoogleLogoProvider(_VisionProvider):
    name = "google-vision-logos"
    price_key = "vision_logo"
    feature = "LOGO_DETECTION"
    stage = "Logo detection"

    def parse(self, hits: list[Hit], frames: list[Frame]) -> list[DetectedItem]:
        found: dict[str, _Logo] = {}
        flags: set[str] = set()
        marks: dict[str, _Logo] = {}  # characters and mascots, which only the AI picture check reports
        for hit in hits:
            for ann in hit.reply.get("logoAnnotations", []):
                label = str(ann.get("description", "")).strip()
                if not label:
                    continue
                if _FLAG.search(label):  # bunting and flags are not corporate branding
                    flags.add(label)
                    continue
                logo = found.setdefault(label.casefold(), _Logo(label, str(ann.get("mid", ""))))
                score = float(ann.get("score", 0.0))
                box = box_from_poly(ann.get("boundingPoly", {}), hit.size, hit.frame.timestamp_s)
                logo.positions.append(hit.position)
                if box:
                    logo.boxes.append(box)
                    if score > logo.score:
                        logo.best = (hit.frame.path, box)
                logo.score = max(logo.score, score)
            for ann in hit.reply.get("trademarkAnnotations", []):
                score = float(ann.get("score", 0.0))
                if score < CHARACTER_MIN_SCORE:
                    continue
                label = character_mark(str(ann["description"]))
                mark = marks.setdefault(label.casefold(), _Logo(label, ""))
                mark.positions.append(hit.position)
                mark.score = max(mark.score, score)
                if box := box_from_poly(ann.get("boundingPoly", {}), hit.size, hit.frame.timestamp_s):
                    mark.boxes.append(box)
        if flags:
            self.notices.append(f"{self.stage}: flags were found but are not treated as branding: "
                                f"{', '.join(sorted(flags))}.")
        logos = merge_same_spot(list(found.values()))
        # A high score is no proof of the name: a Vegemite mug was called Marmite at 0.73 and at 0.84.
        self._read_names(logos)
        reliable = [e for e in logos if e.name_confirmed
                    or (e.score >= LOGO_SURE_SCORE and not lettering_disagrees(e.label, e.lettering))]
        unclear = join_known([e for e in logos if e not in reliable], reliable)
        items = [self._item(e, frames) for e in reliable]
        items += [trademark_item(m.label, m.positions, m.score, frames, m.boxes,
                                 found_by=f"{self._client.source} recognised") for m in marks.values()]
        if unclear:
            items.append(self._unclear_item(unclear, frames))
        return items

    def _read_names(self, logos: list[_Logo]) -> None:
        """Read the lettering on each logo, so its name can be confirmed or ruled out."""
        for start in range(0, len(logos), MAX_IMAGES_PER_REQUEST):
            batch, crops = [], []
            for logo in logos[start:start + MAX_IMAGES_PER_REQUEST]:
                if logo.best is not None:
                    batch.append(logo)
                    crops.append(crop_jpeg(*logo.best))
            if not batch:
                continue
            try:
                replies = self._call(crops, "TEXT_DETECTION")
            except GoogleApiError:
                continue  # nothing is confirmed or ruled out
            self.extra_units["vision_text"] = self.extra_units.get("vision_text", 0) + len(batch)
            for logo, reply in zip(batch, replies, strict=False):
                logo.lettering = _plain_text(reply)
                logo.name_confirmed = name_is_written(logo.label, logo.lettering)

    def _item(self, e: _Logo, frames: list[Frame]) -> DetectedItem:
        share = max((b.w * b.h for b in e.boxes), default=None)
        attributes = {k: v for k, v in (("mid", e.mid), ("also_matched_as", ", ".join(e.also)),
                                        ("lettering", e.lettering)) if v}
        return DetectedItem(
            label=shown_name(e.label, e.lettering, e.score), finding_type=FindingType.LOGO,
            confidence=min(1.0, e.score), appearances=appearance_ranges(e.positions, frames), boxes=e.boxes,
            max_frame_share=round(share, 4) if share is not None else None, attributes=attributes,
            evidence=[Evidence(kind="logo_model", detail=(
                f"{self._client.source} logo detection: {self._client.logo_measure} {e.score:.2f} "
                f"in {len(set(e.positions))} analysed frame(s)"
                + (f"; the lettering on it reads \"{e.lettering}\"" if e.name_confirmed else "")))])

    @staticmethod
    def _unclear_item(logos: list[_Logo], frames: list[Frame]) -> DetectedItem:
        """One finding for all the logos whose name could not be relied on."""
        logos = sorted(logos, key=lambda e: min(e.positions))
        n = len(logos)
        return DetectedItem(
            label=f"Unclear logo{'s' if n > 1 else ''} to identify ({n})", finding_type=FindingType.LOGO,
            confidence=min(1.0, max(e.score for e in logos)),
            appearances=appearance_ranges([p for e in logos for p in e.positions], frames),
            boxes=[b for e in logos for b in e.boxes], attributes={"grouped": str(n), "brand_kind": "unidentified"},
            # The names that could not be relied on are not repeated: this goes into a signed document, and
            # they are mostly wrong (a Union Jack heart was offered as a political party).
            evidence=[Evidence(kind="logo_model", detail=(
                f"{_clock(frames[min(e.positions)].timestamp_s)}: "
                + (f"the lettering reads \"{e.lettering}\"" if e.lettering else "no readable lettering")))
                for e in logos])


def lettering_reader(client: GoogleApiClient) -> Callable[[list[tuple[str, Box]]], list[str]]:
    """Reads the lettering inside each (picture, box). What cannot be read comes back empty."""
    vision = GoogleLogoProvider(client)

    def read(spots: list[tuple[str, Box]]) -> list[str]:
        texts: list[str] = []
        for start in range(0, len(spots), MAX_IMAGES_PER_REQUEST):
            batch = spots[start:start + MAX_IMAGES_PER_REQUEST]
            try:
                replies = vision._call([crop_jpeg(path, box) for path, box in batch], "TEXT_DETECTION")
            except GoogleApiError:
                replies = []
            replies += [{}] * (len(batch) - len(replies))
            texts += [_plain_text(reply) for reply in replies]
        return texts

    return read


class GoogleLandmarkProvider(_VisionProvider):
    name = "google-vision-landmarks"
    price_key = "vision_landmark"
    feature = "LANDMARK_DETECTION"
    stage = "Location detection"

    def parse(self, hits: list[Hit], frames: list[Frame]) -> list[DetectedItem]:
        found: dict[str, dict[str, Any]] = {}
        for hit in hits:
            for ann in hit.reply.get("landmarkAnnotations", []):
                label = str(ann.get("description", "")).strip()
                if not label:
                    continue
                entry = found.setdefault(label.casefold(), {"label": label, "positions": [], "boxes": [],
                                                            "score": 0.0, "mid": ann.get("mid", ""), "latlng": None})
                entry["positions"].append(hit.position)
                entry["score"] = max(entry["score"], float(ann.get("score", 0.0)))
                box = box_from_poly(ann.get("boundingPoly", {}), hit.size, hit.frame.timestamp_s)
                if box:
                    entry["boxes"].append(box)
                if entry["latlng"] is None and ann.get("locations"):
                    entry["latlng"] = ann["locations"][0].get("latLng")
        items = []
        for e in found.values():
            attributes = {"detector": "landmark", **({"mid": e["mid"]} if e["mid"] else {})}
            if e["latlng"]:
                attributes.update(lat=f"{e['latlng']['latitude']:.5f}", lng=f"{e['latlng']['longitude']:.5f}")
            items.append(DetectedItem(
                label=e["label"], finding_type=FindingType.LOCATION, confidence=min(1.0, e["score"]),
                appearances=appearance_ranges(e["positions"], frames), boxes=e["boxes"], attributes=attributes,
                evidence=[Evidence(kind="landmark_model", detail=(
                    f"{self._client.source} landmark detection: {self._client.place_measure} {e['score']:.0%} "
                    f"in {len(set(e['positions']))} analysed frame(s)"))]))
        return items


# Hosts that sell or hold archive and stock imagery. A match here is a strong sign the picture
# is licensed third-party or archive material; any other match is recorded as an online match.
_STOCK_HOSTS = re.compile(
    r"(gettyimages|alamy|shutterstock|istockphoto|depositphotos|dreamstime|123rf|pond5|bridgeman"
    r"|topfoto|mirrorpix|stock\.adobe|adobestock|rex features|reuters\.com/pictures)", re.I)
_ARCHIVE_HOSTS = re.compile(
    r"(nationalarchives\.gov\.uk|britishpathe|iwm\.org\.uk|archive\.org|loc\.gov|bl\.uk"
    r"|bfi\.org\.uk|europeana\.eu)", re.I)


BLANK_CONTRAST = 12.0  # standard deviation of brightness; a fade to black is about 0


def is_blank(path: str) -> bool:
    """A black, white or plain frame. It "matches" thousands of images online and shows nothing."""
    with Image.open(path) as image:
        return ImageStat.Stat(image.convert("L")).stddev[0] < BLANK_CONTRAST


def copies_online(web: dict[str, Any]) -> list[tuple[str, str]]:
    """(address, page title) of the pages Google says hold this very image, or a crop of it."""
    return [(p["url"], re.sub(r"<[^>]+>", "", str(p.get("pageTitle", ""))))
            for p in web.get("pagesWithMatchingImages", [])
            if p.get("url") and (p.get("fullMatchingImages") or p.get("partialMatchingImages"))]


def names_programme(title: str, text: str) -> bool:
    words = re.findall(r"[a-z0-9]+", title.casefold())
    return bool(words) and " ".join(words) in " ".join(re.findall(r"[a-z0-9]+", text.casefold()))


def _origin(hosts: list[str]) -> str:
    joined = " ".join(hosts)
    if _STOCK_HOSTS.search(joined):
        return "stock library"
    if _ARCHIVE_HOSTS.search(joined):
        return "archive"
    return "unknown"


def trademark_item(name: str, positions: list[int], score: float, frames: list[Frame],
                   boxes: list[Box] | None = None, found_by: str = "Google's web answer for this picture names"
                   ) -> DetectedItem:
    """A finding for brand imagery that was recognised without a logo or a name on it (HSE-07)."""
    return DetectedItem(
        label=f"{TRADEMARK_LABEL}{name}", finding_type=FindingType.LOGO, confidence=min(1.0, score),
        appearances=appearance_ranges(positions, frames), boxes=boxes or [],
        attributes={"brand_kind": "trademark"},
        evidence=[Evidence(kind="web_source", detail=(
            f"{found_by} {name} (score {score:.2f}). Check it by eye."))])


class GoogleWebProvider(_VisionProvider):
    """Whole-frame web matching: finds a shot that is itself an image published online.

    Only a true copy counts (``fullMatchingImages``). Google also lists pages that merely have a similar
    subject, with no matching image: on four test programmes all of those were false ("bed sheet",
    "studio couch"). Pictures inside a larger shot are found by ``google_pictures.py``.
    """

    title = ""  # set by the pipeline, to recognise publicity for the programme itself

    name = "google-vision-web"
    price_key = "vision_web"
    feature = "WEB_DETECTION"
    stage = "Web matching of artwork and archive"

    def parse(self, hits: list[Hit], frames: list[Frame]) -> list[DetectedItem]:
        found: dict[str, dict[str, Any]] = {}
        marks: dict[str, list[tuple[int, float]]] = {}
        own = 0
        for hit in hits:
            web = hit.reply.get("webDetection") or {}
            full = [m["url"] for m in web.get("fullMatchingImages", []) if m.get("url")]
            copies = copies_online(web)
            if (mark := trademark_in(web)) and not names_programme(self.title, mark[0]):
                marks.setdefault(mark[0], []).append((hit.position, mark[1]))
            if not full or is_blank(hit.frame.path):
                continue
            if copies and names_programme(self.title, " ".join(title for _, title in copies)):
                own += 1  # publicity for this programme, not third-party material
                continue
            pages = [u for u, _ in copies]
            entities = [(float(e.get("score", 0.0)), e["description"]) for e in web.get("webEntities", [])
                        if e.get("description")]
            guesses = [g["label"] for g in web.get("bestGuessLabels", []) if g.get("label")]
            label = guesses[0] if guesses else (max(entities)[1] if entities else "Image matched online")
            entry = found.setdefault(label.casefold(), {"label": label, "positions": [], "urls": [],
                                                        "pages": 0, "images": 0, "score": 0.0})
            entry["positions"].append(hit.position)
            entry["urls"] += [(u, "page") for u in pages] + [(u, "image") for u in full]
            entry["pages"] += len(pages)
            entry["images"] += len(full)
            entry["score"] = max([entry["score"], *(s for s, _ in entities)])
        if own:
            self.notices.append(f"{own} shot(s) are already online as publicity for this programme; not reported.")
        items = [trademark_item(name, [p for p, _ in seen], max(s for _, s in seen), frames)
                 for name, seen in marks.items()]
        for e in found.values():
            urls = list(dict.fromkeys(e["urls"]))
            hosts = [h for h in (urlsplit(u).hostname for u, _ in urls) if h]
            origin = _origin(hosts)
            items.append(DetectedItem(
                label=e["label"], finding_type=FindingType.ARTWORK,
                confidence=min(1.0, e["score"]) if e["score"] else 0.5,
                appearances=appearance_ranges(e["positions"], frames),
                attributes={"web_matches": str(e["pages"] + e["images"]), "likely_origin": origin,
                            "material": "archive" if origin != "unknown" else "online_match"},
                evidence=[Evidence(kind="web_source", detail=(
                    f"Google Cloud Vision web detection: {e['images']} matching image(s) and "
                    f"{e['pages']} page(s) found online; origin judged from site names only"
                    + ("" if e["score"] else "; no entity score returned, 0.5 recorded")))]
                + [Evidence(kind="web_source", source_url=u,
                            detail=f"Matching {kind} on {urlsplit(u).hostname}")
                   for u, kind in urls[:MAX_WEB_EVIDENCE]]))
        return items


_SCHOOL = re.compile(r"\b(school|academy|college|nursery|sixth form)\b", re.I)
_STREET = re.compile(r"\b[A-Z][a-z]+ (Road|Street|Lane|Avenue|Close|Drive|Crescent|Terrace|Court|Gardens|Place)\b")
_UK_PLATE = re.compile(r"\b[A-Z]{2}\d{2}\s?[A-Z]{3}\b")
MIN_TEXT_CHARS = 3
LOWER_THIRD = 0.6  # text centred below this fraction of the picture height reads as a caption


def classify_text(text: str, centre_y: float | None) -> dict[str, str]:
    """Attributes the compliance rules read: what the text could identify, and whether it is a caption."""
    attributes: dict[str, str] = {}
    if _SCHOOL.search(text):
        attributes["identifying"] = "school"
    elif _UK_PLATE.search(text):
        attributes["identifying"] = "number_plate"
    elif _STREET.search(text):
        attributes["identifying"] = "street_sign"
    if centre_y is not None and centre_y >= LOWER_THIRD:
        attributes["text_kind"] = "caption"
    return attributes


def _letter_height(word: dict[str, Any]) -> float:
    """Height of a word in pixels, measured along its own side so that a tilted sign is not overstated."""
    corners = [(float(v.get("x", 0)), float(v.get("y", 0))) for v in word.get("boundingBox", {}).get("vertices", [])]
    return math.dist(corners[0], corners[3]) if len(corners) == 4 else 0.0


def _paragraph_texts(reply: dict[str, Any],
                     size: tuple[int, int]) -> list[tuple[str, float | None, float, dict[str, Any]]]:
    """(text, centre height in the picture, height of its largest word as a share of the picture, its outline)."""
    out: list[tuple[str, float | None, float, dict[str, Any]]] = []
    for page in (reply.get("fullTextAnnotation") or {}).get("pages", []):
        height = float(page.get("height") or size[1])
        for block in page.get("blocks", []):
            ys = [float(v.get("y", 0)) for v in block.get("boundingBox", {}).get("vertices", [])]
            centre = (min(ys) + max(ys)) / 2 / height if ys and height else None
            for paragraph in block.get("paragraphs", []):
                words = ["".join(s.get("text", "") for s in w.get("symbols", [])) for w in paragraph.get("words", [])]
                text = " ".join(w for w in words if w).strip()
                if len(text) >= MIN_TEXT_CHARS and any(c.isalnum() for c in text):
                    tallest = max(map(_letter_height, paragraph.get("words", [])), default=0.0)
                    out.append((text, centre, tallest / height if height else 0.0, paragraph.get("boundingBox", {})))
    return out


class GoogleTextProvider(_VisionProvider):
    name = "google-vision-text"
    price_key = "vision_text"
    feature = "TEXT_DETECTION"
    stage = "On-screen text reading"

    def parse(self, hits: list[Hit], frames: list[Frame]) -> list[DetectedItem]:
        found: dict[str, dict[str, Any]] = {}
        for hit in hits:
            for text, centre, height, outline in _paragraph_texts(hit.reply, hit.size):
                entry = found.setdefault(" ".join(text.casefold().split()),
                                         {"text": text, "positions": [], "boxes": [], "centre": centre,
                                          "height": height})
                entry["positions"].append(hit.position)
                box = box_from_poly(outline, hit.size, hit.frame.timestamp_s)
                if box is not None:
                    entry["boxes"].append(box)
                entry["height"] = max(entry["height"], height)
                if centre is not None:  # a caption is low in the picture every time it is seen
                    entry["centre"] = min(centre, entry["centre"] if entry["centre"] is not None else centre)
        return [DetectedItem(
            label=e["text"], finding_type=FindingType.IDENTIFIER, confidence=OCR_CONFIDENCE_NOT_REPORTED,
            appearances=appearance_ranges(e["positions"], frames), boxes=e["boxes"],
            attributes={**classify_text(e["text"], e["centre"]), "text_height": f"{e['height']:.4f}"},
            evidence=[Evidence(kind="ocr", detail="Google Cloud Vision text detection; "
                                                  "confidence is not reported, a fixed value is recorded")])
            for e in found.values()]
