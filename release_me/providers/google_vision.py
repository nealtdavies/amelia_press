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
before analysis. That can over-state how long something was held (it errs towards flagging
undue prominence), never under-state it; the last frame of a run is a single moment.
"""

from __future__ import annotations

import base64
import io
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from PIL import Image

from ..keyframes import COVERAGE_INTERVAL_S
from ..models import Box, DetectedItem, Evidence, FindingType, Frame, TimeRange
from .google_api import GoogleApiClient, GoogleApiError

VISION_URL = "https://vision.googleapis.com/v1/images:annotate"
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


class _VisionProvider:
    """One Vision feature applied to the analysed frames."""

    sends_images = True  # the pipeline masks faces before calling anything that sets this
    name: str
    price_key: str
    feature: str
    stage: str  # shown in notices, e.g. "Logo detection"

    def __init__(self, client: GoogleApiClient) -> None:
        self._client = client
        self.notices: list[str] = []

    def parse(self, hits: list[Hit], frames: list[Frame]) -> list[DetectedItem]:
        raise NotImplementedError

    def analyse(self, frames: list[Frame]) -> list[DetectedItem]:
        self.notices = []
        hits: list[Hit] = []
        failed: list[tuple[float, str]] = []  # (time in the programme, what Google said)
        for batch in _batches(frames):
            try:
                replies = self._call([data for _, _, data, _ in batch])
                if len(replies) != len(batch):
                    raise GoogleApiError(f"Google answered {len(replies)} of {len(batch)} images")
            except GoogleApiError as exc:
                failed += [(frame.timestamp_s, str(exc)) for _, frame, _, _ in batch]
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

    def _call(self, images: list[bytes]) -> list[dict[str, Any]]:
        payload = {"requests": [{"image": {"content": base64.b64encode(data).decode("ascii")},
                                 "features": [{"type": self.feature}]} for data in images]}
        return self._client.post_json(VISION_URL, payload).get("responses", [])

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


class GoogleLogoProvider(_VisionProvider):
    name = "google-vision-logos"
    price_key = "vision_logo"
    feature = "LOGO_DETECTION"
    stage = "Logo detection"

    def parse(self, hits: list[Hit], frames: list[Frame]) -> list[DetectedItem]:
        found: dict[str, dict[str, Any]] = {}
        flags: set[str] = set()
        for hit in hits:
            for ann in hit.reply.get("logoAnnotations", []):
                label = str(ann.get("description", "")).strip()
                if not label:
                    continue
                if _FLAG.search(label):  # bunting and flags are not corporate branding
                    flags.add(label)
                    continue
                entry = found.setdefault(label.casefold(), {"label": label, "positions": [], "boxes": [],
                                                            "score": 0.0, "mid": ann.get("mid", "")})
                entry["positions"].append(hit.position)
                entry["score"] = max(entry["score"], float(ann.get("score", 0.0)))
                box = box_from_poly(ann.get("boundingPoly", {}), hit.size, hit.frame.timestamp_s)
                if box:
                    entry["boxes"].append(box)
        if flags:
            self.notices.append(f"{self.stage}: flags were found but are not treated as branding: "
                                f"{', '.join(sorted(flags))}.")
        items = []
        for e in found.values():
            share = max((b.w * b.h for b in e["boxes"]), default=None)
            items.append(DetectedItem(
                label=e["label"], finding_type=FindingType.LOGO, confidence=min(1.0, e["score"]),
                appearances=appearance_ranges(e["positions"], frames), boxes=e["boxes"],
                max_frame_share=round(share, 4) if share is not None else None,
                attributes={"mid": e["mid"]} if e["mid"] else {},
                evidence=[Evidence(kind="logo_model", detail=(
                    f"Google Cloud Vision logo detection: best score {e['score']:.2f} "
                    f"in {len(set(e['positions']))} analysed frame(s)"))]))
        return items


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
                    f"Google Cloud Vision landmark detection: best score {e['score']:.2f} "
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


def _origin(hosts: list[str]) -> str:
    joined = " ".join(hosts)
    if _STOCK_HOSTS.search(joined):
        return "stock library"
    if _ARCHIVE_HOSTS.search(joined):
        return "archive"
    return "unknown"


class GoogleWebProvider(_VisionProvider):
    """Whole-frame web matching: finds a shot that is itself an image published online.

    It cannot find a photograph or painting that appears inside a larger shot; that needs the
    picture located and cropped first, which is not built yet (docs/GOOGLE.md).
    """

    name = "google-vision-web"
    price_key = "vision_web"
    feature = "WEB_DETECTION"
    stage = "Web matching of artwork and archive"

    def parse(self, hits: list[Hit], frames: list[Frame]) -> list[DetectedItem]:
        found: dict[str, dict[str, Any]] = {}
        for hit in hits:
            web = hit.reply.get("webDetection") or {}
            full = [m["url"] for m in web.get("fullMatchingImages", []) if m.get("url")]
            pages = [p["url"] for p in web.get("pagesWithMatchingImages", []) if p.get("url")]
            if not full and not pages:
                continue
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
        items = []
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


def _paragraph_texts(reply: dict[str, Any], size: tuple[int, int]) -> list[tuple[str, float | None]]:
    out: list[tuple[str, float | None]] = []
    for page in (reply.get("fullTextAnnotation") or {}).get("pages", []):
        height = float(page.get("height") or size[1])
        for block in page.get("blocks", []):
            ys = [float(v.get("y", 0)) for v in block.get("boundingBox", {}).get("vertices", [])]
            centre = (min(ys) + max(ys)) / 2 / height if ys and height else None
            for paragraph in block.get("paragraphs", []):
                words = ["".join(s.get("text", "") for s in w.get("symbols", [])) for w in paragraph.get("words", [])]
                text = " ".join(w for w in words if w).strip()
                if len(text) >= MIN_TEXT_CHARS and any(c.isalnum() for c in text):
                    out.append((text, centre))
    return out


class GoogleTextProvider(_VisionProvider):
    name = "google-vision-text"
    price_key = "vision_text"
    feature = "TEXT_DETECTION"
    stage = "On-screen text reading"

    def parse(self, hits: list[Hit], frames: list[Frame]) -> list[DetectedItem]:
        found: dict[str, dict[str, Any]] = {}
        for hit in hits:
            for text, centre in _paragraph_texts(hit.reply, hit.size):
                entry = found.setdefault(" ".join(text.casefold().split()),
                                         {"text": text, "positions": [], "centre": centre})
                entry["positions"].append(hit.position)
        return [DetectedItem(
            label=e["text"], finding_type=FindingType.IDENTIFIER, confidence=OCR_CONFIDENCE_NOT_REPORTED,
            appearances=appearance_ranges(e["positions"], frames),
            attributes=classify_text(e["text"], e["centre"]),
            evidence=[Evidence(kind="ocr", detail="Google Cloud Vision text detection; "
                                                  "confidence is not reported, a fixed value is recorded")])
            for e in found.values()]
