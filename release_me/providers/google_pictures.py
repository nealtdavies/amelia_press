"""Pictures, prints and posters seen inside a shot, each reported once and checked for a copy online.

Whole-frame web matching (``GoogleWebProvider``) only finds a shot that *is* a published image. Art on a
wall needs to be located first, so this adapter:

1. asks Vision's OBJECT_LOCALIZATION where the picture frames and posters are;
2. groups views of the same picture (SIFT features and a RANSAC homography, both in OpenCV), so a
   picture seen in ten shots is one finding, not ten;
3. sends the best view of each picture, cropped, to WEB_DETECTION, and reports a copy only if Google
   returned an actual matching image, not merely a page about the same subject.

A picture with a face in it, or in front of it, is not looked up online: it is usually a family
photograph and may show a child (CHD-08).

A picture gets a finding of its own if it fills a good part of the shot (the BRD-02 close-up size) or has
a copy online. The small ones in the background of a room are gathered into one finding, or two when some
of them show faces, that lists when each is seen.
"""

from __future__ import annotations

import io
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import numpy as np
from PIL import Image

from ..keyframes import appearance_ranges
from ..models import Box, DetectedItem, Evidence, FindingType, Frame
from ..rules import Thresholds
from ..trademarks import trademark_in
from .google_api import GoogleApiError
from .google_vision import (
    MAX_IMAGES_PER_REQUEST,
    MAX_WEB_EVIDENCE,
    Hit,
    VisionClient,
    _clock,
    _origin,
    _VisionProvider,
    box_from_poly,
    copies_online,
    trademark_item,
)

PICTURE_NAMES = frozenset({"picture frame", "poster", "painting"})
MIN_SCORE = 0.5
MIN_AREA = 0.005  # of the frame; anything smaller cannot be made out
MATCH_SIDE_PX = 320  # crops are compared at this size
RATIO_TEST = 0.75  # Lowe's ratio test
MIN_INLIERS = 10  # matched points that agree on one viewpoint before two views are "the same picture"
VIEWS_COMPARED = 6  # per picture, the most recent views a new one is compared with
MAX_LOOKUPS = 40
FACE_NOTE = "A face is visible in it or in front of it, so it was not searched for online."

FaceCheck = Callable[[np.ndarray], bool]


@dataclass
class _View:
    position: int
    box: Box
    crop: Image.Image
    score: float

    @property
    def area(self) -> float:
        return self.box.w * self.box.h


@dataclass
class _Picture:
    views: list[_View] = field(default_factory=list)
    features: list[Any] = field(default_factory=list)

    @property
    def best(self) -> _View:
        return max(self.views, key=lambda v: v.area * v.score)


class _Matcher:
    """Decides whether two crops show the same picture."""

    def __init__(self) -> None:
        import cv2  # optional dependency, present wherever faces are analysed

        self._cv2 = cv2
        self._sift = cv2.SIFT.create(nfeatures=400)
        self._pairs = cv2.BFMatcher(cv2.NORM_L2)

    def features(self, crop: Image.Image) -> Any:
        grey = np.asarray(crop.convert("L"))
        scale = MATCH_SIDE_PX / max(grey.shape)
        grey = self._cv2.resize(grey, None, fx=scale, fy=scale, interpolation=self._cv2.INTER_LINEAR)
        return self._sift.detectAndCompute(grey, None)

    def same(self, a: Any, b: Any) -> bool:
        (points_a, desc_a), (points_b, desc_b) = a, b
        if desc_a is None or desc_b is None or len(points_a) < MIN_INLIERS or len(points_b) < MIN_INLIERS:
            return False
        good = [m[0] for m in self._pairs.knnMatch(desc_a, desc_b, k=2)
                if len(m) == 2 and m[0].distance < RATIO_TEST * m[1].distance]
        if len(good) < MIN_INLIERS:
            return False
        source = np.array([points_a[m.queryIdx].pt for m in good], dtype=np.float32)
        target = np.array([points_b[m.trainIdx].pt for m in good], dtype=np.float32)
        _, inliers = self._cv2.findHomography(source, target, self._cv2.RANSAC, 6.0)
        return inliers is not None and int(inliers.sum()) >= MIN_INLIERS


class GooglePictureProvider(_VisionProvider):
    name = "google-vision-pictures"
    price_key = "vision_object"
    feature = "OBJECT_LOCALIZATION"
    stage = "Pictures and posters in shot"

    def __init__(self, client: VisionClient, contains_face: FaceCheck | None = None,
                 max_lookups: int = MAX_LOOKUPS, *, search_online: bool = True) -> None:
        super().__init__(client)
        self._contains_face = contains_face
        self.max_lookups = max_lookups
        self.search_online = search_online  # False keeps pictures in Europe: the search is offered only outside it

    def parse(self, hits: list[Hit], frames: list[Frame]) -> list[DetectedItem]:
        pictures = self._group(self._views(hits))
        pictures.sort(key=lambda p: -p.best.area)
        faces = [self._shows_face(p) for p in pictures]
        searchable = [p for p, face in zip(pictures, faces, strict=True) if not face]
        lookups = searchable[:self.max_lookups] if self.search_online else []
        replies = self._look_up([p.best.crop for p in lookups])
        online = {id(p): reply for p, reply in zip(lookups, replies, strict=True)}
        items: list[DetectedItem] = []
        small: dict[bool, list[_Picture]] = {False: [], True: []}
        for picture, face in zip(pictures, faces, strict=True):
            reply = online.get(id(picture))
            if mark := trademark_in((reply or {}).get("webDetection") or {}):
                items.append(trademark_item(mark[0], [v.position for v in picture.views], mark[1], frames,
                                            [v.box for v in picture.views]))
                continue
            has_copy = bool(copies_online((reply or {}).get("webDetection") or {}))
            if has_copy or picture.best.area >= Thresholds().closeup_frame_share:
                items.append(self._item(picture, face, reply, frames))
            else:
                small[face].append(picture)
        items.sort(key=lambda i: i.appearances[0].start_s)
        unsearched = sum(not faces[i] and online.get(id(p)) is None for i, p in enumerate(pictures))
        if unsearched and self.search_online:  # otherwise the report already says none were searched
            self.notices.append(f"{self.stage}: {unsearched} picture(s) were not checked for a copy online.")
        return items + [self._background_item(group, face, frames) for face, group in small.items() if group]

    def _background_item(self, pictures: list[_Picture], face: bool, frames: list[Frame]) -> DetectedItem:
        pictures = sorted(pictures, key=lambda p: p.views[0].position)
        views = [v for p in pictures for v in p.views]
        seen = ", ".join(dict.fromkeys(_clock(frames[p.views[0].position].timestamp_s) for p in pictures))
        n = len(pictures)
        what = f"Background picture{'s' if n > 1 else ''}"
        return DetectedItem(
            label=what + (" with a face visible" if face else "") + (f" ({n})" if n > 1 else ""),
            finding_type=FindingType.ARTWORK, confidence=max(v.score for v in views),
            appearances=appearance_ranges([v.position for v in views], frames), boxes=[v.box for v in views],
            attributes={"grouped": str(n), "seen_in_frames": str(len(views)),
                        "material": "archive" if face else "picture"},
            evidence=[Evidence(kind="picture", detail=(
                f"Small pictures on walls or shelves, first seen at {seen}. "
                + ("Faces are visible in them or in front of them, so they were not searched for online. Check "
                   "whether any is a family photograph that needs permission."
                   if face else "Those searched for online had no copy there." if self.search_online
                   else "They were not searched for online. Check who made them.")))])

    def _views(self, hits: list[Hit]) -> list[_View]:
        views = []
        for hit in hits:
            boxes = []
            for ann in hit.reply.get("localizedObjectAnnotations", []):
                if str(ann.get("name", "")).casefold() not in PICTURE_NAMES or float(ann.get("score", 0)) < MIN_SCORE:
                    continue
                # These polygons are already fractions of the picture (``normalizedVertices``).
                box = box_from_poly(ann.get("boundingPoly", {}), (1, 1), hit.frame.timestamp_s)
                if box is not None and box.w * box.h >= MIN_AREA:
                    boxes.append((box, float(ann["score"])))
            if not boxes:
                continue
            with Image.open(hit.frame.path) as source:
                image = source.convert("RGB")
            width, height = image.size
            for box, score in boxes:
                crop = image.crop((round(box.x * width), round(box.y * height),
                                   round((box.x + box.w) * width), round((box.y + box.h) * height)))
                if min(crop.size) >= 8:
                    views.append(_View(hit.position, box, crop, score))
        return views

    def _group(self, views: list[_View]) -> list[_Picture]:
        if not views:
            return []
        matcher = _Matcher()
        pictures: list[_Picture] = []
        for view in views:
            features = matcher.features(view.crop)
            home = next((p for p in pictures if any(matcher.same(features, f) for f in p.features[-VIEWS_COMPARED:])),
                        None)
            if home is None:
                home = _Picture()
                pictures.append(home)
            home.views.append(view)
            home.features.append(features)
        return pictures

    def _shows_face(self, picture: _Picture) -> bool:
        if self._contains_face is None:
            return True  # cannot tell, so treat it as if it did: nothing is sent
        views = sorted(picture.views, key=lambda v: -v.area)[:VIEWS_COMPARED]
        return any(self._contains_face(np.asarray(v.crop)[:, :, ::-1].copy()) for v in views)

    def _look_up(self, crops: list[Image.Image]) -> list[dict[str, Any] | None]:
        replies: list[dict[str, Any] | None] = []
        for start in range(0, len(crops), MAX_IMAGES_PER_REQUEST):
            batch = []
            for crop in crops[start:start + MAX_IMAGES_PER_REQUEST]:
                buffer = io.BytesIO()
                crop.save(buffer, "JPEG", quality=92)
                batch.append(buffer.getvalue())
            try:
                answer = self._call(batch, "WEB_DETECTION")
                if len(answer) != len(batch):
                    raise GoogleApiError(f"Google answered {len(answer)} of {len(batch)} images")
                replies += [None if "error" in a else a for a in answer]
                self.extra_units["vision_web"] = self.extra_units.get("vision_web", 0) + len(batch)
            except GoogleApiError as exc:
                replies += [None] * len(batch)
                self.notices.append(f"{self.stage}: {len(batch)} picture(s) could not be looked up online ({exc}).")
        return replies

    def _item(self, picture: _Picture, face: bool, reply: dict[str, Any] | None, frames: list[Frame]) -> DetectedItem:
        views = picture.views
        web = (reply or {}).get("webDetection") or {}
        copies = copies_online(web)
        hosts = [h for h in (urlsplit(u).hostname for u, _ in copies) if h]
        origin = _origin(hosts)
        guess = next((g["label"] for g in web.get("bestGuessLabels", []) if g.get("label")), "")
        attributes = {"material": "archive" if origin != "unknown" else "picture", "seen_in_frames": str(len(views))}
        if face:
            label, note = "Picture with a face visible", f"{FACE_NOTE} If it is a photograph, check who took it."
        elif copies:
            label, note = f"Picture found online: {guess or 'untitled'}", (
                f"The same picture is published on {', '.join(dict.fromkeys(hosts))}. Check who owns it.")
            attributes["likely_origin"] = origin
        elif reply is None:
            label, note = "Picture or poster", "It was not searched for online. Check who made it."
        else:
            label, note = "Picture or poster", "No copy was found online. Check who made it."
            if guess:
                attributes["looks_like"] = guess
        return DetectedItem(
            label=label, finding_type=FindingType.ARTWORK, confidence=max(v.score for v in views),
            appearances=appearance_ranges([v.position for v in views], frames), boxes=[v.box for v in views],
            max_frame_share=round(picture.best.area, 4), attributes=attributes,
            evidence=[Evidence(kind="picture", detail=note),
                      *(Evidence(kind="web_source", source_url=u, detail=f"Same image: {title or urlsplit(u).hostname}")
                        for u, title in copies[:MAX_WEB_EVIDENCE])])
