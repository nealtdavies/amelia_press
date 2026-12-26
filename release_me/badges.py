"""Badges and logos on clothing that nothing else could name (HSE-08).

The logo service only reports brands it knows, so an ape's head on a sweatshirt is silently missed. This stage
asks a different question, "is there a logo here?", with a model that finds things from a plain description:
OWLv2 (Google, Apache-2.0), run on our own server with ONNX Runtime.

Badges are small, so the model is shown the clothing of each main person close up, not whole frames. What it
finds gets a second, closer look, in which "logo" has to beat things that are often mistaken for one: jewellery, a
collar, a zip. What is left is compared with everything already named, and the rest is reported once per wearer
for a person to identify. It never says whose badge it is.

Finding anything like a logo first and filtering it afterwards is the usual design for brands that are not known
in advance: https://arxiv.org/abs/1911.07440 and https://arxiv.org/abs/1710.10891 (docs/BRANDS.md).

Model: https://huggingface.co/onnx-community/owlv2-base-patch16-ensemble-ONNX
Preprocessing and output layout: https://huggingface.co/docs/transformers/model_doc/owlv2
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from .camera_shots import MAX_GAP_S
from .face_grouping import MIN_CLEAR_SIGHTINGS
from .keyframes import evenly_sample
from .models import Box, DetectedItem, Evidence, FindingType, Frame, PersonCandidate, TimeRange
from .signs import is_known_wording

BADGE_MODEL = "owlv2_base_patch16_ensemble_int8.onnx"
# What to look for, as the model's own tokenizer encodes it: "a logo", "a badge on clothing",
# "a brand logo on a shirt". Fixed, so the tokenizer is not needed at run time.
QUERIES: tuple[tuple[int, ...], ...] = (
    (49406, 320, 5750, 49407),
    (49406, 320, 11301, 525, 7425, 49407),
    (49406, 320, 2896, 5750, 525, 320, 2523, 49407),
)
NOT_LOGOS: tuple[tuple[int, ...], ...] = (
    (49406, 320, 7385, 49407),  # a necklace
    (49406, 320, 4055, 49407),  # a flower
    (49406, 320, 2523, 13497, 49407),  # a shirt collar
    (49406, 320, 8007, 49407),  # a button
    (49406, 320, 24643, 49407),  # a microphone
    (49406, 320, 2463, 49407),  # a hand
    (49406, 320, 6325, 49407),  # a tattoo
    (49406, 320, 1239, 49407),  # a watch
    (49406, 320, 3365, 49407),  # a bag
    (49406, 10709, 10033, 49407),  # plain fabric
    (49406, 320, 16083, 49407),  # a zip
    (49406, 320, 7373, 21948, 49407),  # a belt buckle
    (49406, 320, 7447, 525, 10033, 49407),  # a pattern on fabric
)
QUERY_LENGTH = 16
INPUT_PX = 960
CELL_PX = INPUT_PX // 2  # four close-ups share one picture: a quarter of the time, and still enlarged
MEAN = np.array([0.48145466, 0.4578275, 0.40821073], np.float32)
STD = np.array([0.26862954, 0.26130258, 0.27577711], np.float32)
PAD_GREY = 127

MIN_BADGE_SCORE = 0.25
MIN_SECOND_SCORE = 0.12  # on the closer look, where it must also beat everything in NOT_LOGOS
SECOND_LOOK_MARGIN = 0.6  # of the badge's longer side
SAME_PLACE_IOU = 0.4
MAX_BADGE_SIDE = 0.8  # of the close-up; a box this big is the garment, not something on it
SAME_BADGE_OVERLAP = 0.3
LOOKS_PER_PERSON = 12
# Clothing in view, measured in face widths and heights from the face box.
SIDE_FACES, TOP_FACES, BOTTOM_FACES = 1.1, 1.05, 4.2
MIN_HEIGHT_FACES = 1.2
MIN_LOOK_PX = 100
BADGE_KIND = "unidentified"


@dataclass(frozen=True)
class Look:
    """One close-up of what a person is wearing."""

    person: int
    frame: Frame
    face: Box


@dataclass(frozen=True)
class Badge:
    person: int
    frame: Frame
    box: Box
    score: float


class BadgeBackend(Protocol):
    def find(self, pictures: list[np.ndarray]) -> list[list[tuple[float, float, float, float, float]]]:
        """For each BGR picture: (score, x, y, w, h) of everything that may be a badge or logo, in pixels."""

    def confirm(self, pictures: list[np.ndarray], places: list[tuple[float, float, float, float]]) -> list[bool]:
        """Is the thing at each (x, y, w, h), one per picture, more like a logo than like anything else?"""


class OwlBadgeBackend:
    def __init__(self, model_dir: Path) -> None:
        import cv2

        self._path = model_dir / BADGE_MODEL
        if not self._path.is_file():
            raise FileNotFoundError(f"Badge model missing: {self._path}")
        self._cv2 = cv2

    @cached_property
    def _session(self) -> Any:
        """Loaded when a scan first needs it: the website holds this object but never scans."""
        import onnxruntime

        return onnxruntime.InferenceSession(str(self._path), providers=["CPUExecutionProvider"])

    def find(self, pictures: list[np.ndarray]) -> list[list[tuple[float, float, float, float, float]]]:
        found: list[list[tuple[float, float, float, float, float]]] = [[] for _ in pictures]
        for start in range(0, len(pictures), 4):
            scales, scores, boxes = self._look(pictures[start:start + 4], QUERIES)
            best = scores.max(axis=1)  # of the descriptions
            for n in np.flatnonzero(best >= MIN_BADGE_SCORE):
                cx, cy, w, h = boxes[n]
                left, top = int(cx >= CELL_PX), int(cy >= CELL_PX)
                cell = 2 * top + left
                if cell < len(scales) and max(w, h) < MAX_BADGE_SIDE * CELL_PX:
                    s = scales[cell]
                    found[start + cell].append((float(best[n]), float(cx - w / 2 - left * CELL_PX) / s,
                                                float(cy - h / 2 - top * CELL_PX) / s, float(w) / s, float(h) / s))
        return found

    def confirm(self, pictures: list[np.ndarray], places: list[tuple[float, float, float, float]]) -> list[bool]:
        answers = []
        for scores in self.scores_at(pictures, places, QUERIES + NOT_LOGOS):
            if scores is None:
                answers.append(False)
                continue
            logo, other = scores[:len(QUERIES)].max(), scores[len(QUERIES):].max()
            answers.append(bool(logo >= MIN_SECOND_SCORE and logo >= other))
        return answers

    def scores_at(self, pictures: list[np.ndarray], places: list[tuple[float, float, float, float]],
                  queries: tuple[tuple[int, ...], ...], overlap: float = SAME_PLACE_IOU) -> list[np.ndarray | None]:
        """For each picture, the best score of each description at its (x, y, w, h), or None if nothing is there.

        ``overlap`` is how much of the two boxes together they must share to be the same thing."""
        answers: list[np.ndarray | None] = []
        for start in range(0, len(pictures), 4):
            scales, scores, boxes = self._look(pictures[start:start + 4], queries)
            x0, y0 = boxes[:, 0] - boxes[:, 2] / 2, boxes[:, 1] - boxes[:, 3] / 2
            for cell, (scale, place) in enumerate(zip(scales, places[start:start + 4], strict=True)):
                top, left = divmod(cell, 2)
                x, y, w, h = (v * scale for v in place)
                x, y = x + left * CELL_PX, y + top * CELL_PX
                shared = (np.clip(np.minimum(x0 + boxes[:, 2], x + w) - np.maximum(x0, x), 0, None)
                          * np.clip(np.minimum(y0 + boxes[:, 3], y + h) - np.maximum(y0, y), 0, None))
                here = scores[shared > overlap * (w * h + boxes[:, 2] * boxes[:, 3] - shared)]
                answers.append(here.max(axis=0) if len(here) else None)
        return answers

    def _look(self, pictures: list[np.ndarray],
              queries: tuple[tuple[int, ...], ...]) -> tuple[list[float], np.ndarray, np.ndarray]:
        """Up to four pictures on one sheet: (scale of each, scores by box and query, boxes in sheet pixels)."""
        sheet = np.full((INPUT_PX, INPUT_PX, 3), PAD_GREY, np.uint8)
        scales = []
        for i, picture in enumerate(pictures):
            height, width = picture.shape[:2]
            scale = CELL_PX / max(height, width)
            size = (max(1, min(CELL_PX, round(width * scale))), max(1, min(CELL_PX, round(height * scale))))
            small = self._cv2.resize(picture, size, interpolation=(
                self._cv2.INTER_AREA if scale < 1 else self._cv2.INTER_CUBIC))
            top, left = divmod(i, 2)
            sheet[top * CELL_PX:top * CELL_PX + size[1], left * CELL_PX:left * CELL_PX + size[0]] = small
            scales.append(scale)
        ids = np.zeros((len(queries), QUERY_LENGTH), np.int64)
        for row, query in enumerate(queries):
            ids[row, :len(query)] = query
        pixels = ((sheet[:, :, ::-1].astype(np.float32) / 255 - MEAN) / STD).transpose(2, 0, 1)[None]
        logits, boxes = self._session.run(["logits", "pred_boxes"], {
            "input_ids": ids, "attention_mask": (ids != 0).astype(np.int64), "pixel_values": pixels})
        return scales, 1 / (1 + np.exp(-logits[0])), boxes[0] * INPUT_PX


def _clothing(face: Box, width: int, height: int) -> tuple[int, int, int, int] | None:
    """The part of the picture (x0, y0, x1, y1) holding this person's clothes, or None if too little shows."""
    x0 = max(0.0, face.x - SIDE_FACES * face.w) * width
    x1 = min(1.0, face.x + (1 + SIDE_FACES) * face.w) * width
    y0 = min(1.0, face.y + TOP_FACES * face.h) * height
    y1 = min(1.0, face.y + BOTTOM_FACES * face.h) * height
    if y1 - y0 < max(MIN_LOOK_PX, MIN_HEIGHT_FACES * face.h * height) or x1 - x0 < MIN_LOOK_PX:
        return None
    return int(x0), int(y0), int(x1), int(y1)


def choose_looks(frames: Sequence[Frame], people: Sequence[PersonCandidate], limit: int,
                 size: tuple[int, int]) -> list[Look]:
    """Close-ups spread through each main person's time on screen, sharing ``limit`` fairly between them.

    People only glimpsed are left out: they are gathered into one line of the report as it is."""
    by_time = {round(f.timestamp_s, 3): f for f in frames}
    choices: list[list[Look]] = []
    for i, person in enumerate(people):
        if person.clear_sightings < MIN_CLEAR_SIGHTINGS:
            continue
        looks = [Look(i, by_time[t], b) for b in person.boxes
                 if (t := round(b.t_s, 3)) in by_time and _clothing(b, *size) is not None]
        if looks:
            choices.append(looks)
    if not choices:
        return []
    each = min(LOOKS_PER_PERSON, max(1, limit // len(choices)))
    return [look for looks in choices for look in evenly_sample(looks, each)][:limit]


def _overlap(a: Box, b: Box) -> float:
    """Shared area as a part of the smaller box: a badge inside a bigger box of the same thing counts fully."""
    w = min(a.x + a.w, b.x + b.w) - max(a.x, b.x)
    h = min(a.y + a.h, b.y + b.h) - max(a.y, b.y)
    return w * h / min(a.w * a.h, b.w * b.h) if w > 0 and h > 0 else 0.0


def _wearer(badge: Box, at_time: list[tuple[int, Box]]) -> int | None:
    """Whose clothing is this on? The nearest face above it, sideways distance measured in face widths."""
    cx, cy = badge.x + badge.w / 2, badge.y + badge.h / 2
    near = [(abs(cx - (f.x + f.w / 2)) / f.w, i) for i, f in at_time
            if f.y + f.h <= cy <= f.y + BOTTOM_FACES * f.h and abs(cx - (f.x + f.w / 2)) <= (0.5 + SIDE_FACES) * f.w]
    return min(near)[1] if near else None


def find_badges(looks: Sequence[Look], people: Sequence[PersonCandidate], backend: BadgeBackend,
                named: Sequence[Box] = ()) -> list[Badge]:
    """Every badge that passes both looks, best first, once per place in a frame. ``named`` are the logos already
    identified."""
    import cv2

    faces: dict[float, list[tuple[int, Box]]] = {}
    for i, person in enumerate(people):
        for b in person.boxes:
            faces.setdefault(round(b.t_s, 3), []).append((i, b))
    pictures, areas = [], []
    for look in looks:
        image = cv2.imread(look.frame.path)
        if image is None or (area := _clothing(look.face, image.shape[1], image.shape[0])) is None:
            continue
        pictures.append(image[area[1]:area[3], area[0]:area[2]])
        areas.append((look, area, image.shape[1], image.shape[0]))
    badges: list[Badge] = []
    for (look, area, width, height), found in zip(areas, backend.find(pictures), strict=True):
        t = round(look.frame.timestamp_s, 3)
        for score, x, y, w, h in found:
            x0, y0 = max(0.0, (area[0] + x) / width), max(0.0, (area[1] + y) / height)
            box = Box(t_s=look.frame.timestamp_s, x=min(1.0, x0), y=min(1.0, y0),
                      w=min(1 - min(1.0, x0), w / width), h=min(1 - min(1.0, y0), h / height))
            wearer = _wearer(box, faces.get(t, []))
            if wearer is not None and box.w * box.h > 0:
                badges.append(Badge(wearer, look.frame, box, score))
    kept: list[Badge] = []
    for badge in sorted(badges, key=lambda b: -b.score):
        here = [b.box for b in kept if b.frame.index == badge.frame.index]
        here += [b for b in named if abs(b.t_s - badge.box.t_s) < 0.01]
        if all(_overlap(badge.box, other) < SAME_BADGE_OVERLAP for other in here):
            kept.append(badge)
    return [b for b, ok in zip(kept, backend.confirm(*_close_up(kept)), strict=True) if ok] if kept else []


def _close_up(badges: list[Badge]) -> tuple[list[np.ndarray], list[tuple[float, float, float, float]]]:
    """Each badge with a little of what surrounds it, and where in that picture it is."""
    import cv2

    pictures, places = [], []
    for badge in badges:
        image = np.asarray(cv2.imread(badge.frame.path))  # it was read a moment ago
        height, width = image.shape[:2]
        x, y, w, h = badge.box.x * width, badge.box.y * height, badge.box.w * width, badge.box.h * height
        margin = SECOND_LOOK_MARGIN * max(w, h)
        x0, y0 = int(max(0, x - margin)), int(max(0, y - margin))
        pictures.append(image[y0:int(min(height, y + h + margin)) + 1, x0:int(min(width, x + w + margin)) + 1])
        places.append((x - x0, y - y0, w, h))
    return pictures, places


class ClothingBadges:
    """The whole stage: look, drop what is already named, and report the rest once per wearer."""

    name = "clothing-badges"

    def __init__(self, backend: BadgeBackend,
                 read: Callable[[list[tuple[str, Box]]], list[str]] | None = None) -> None:
        self._backend = backend
        self._read = read  # reads the lettering at each (picture, box), to recognise what is already reported
        self.readings = 0  # paid calls made in the last run

    def analyse(self, frames: Sequence[Frame], people: Sequence[PersonCandidate], limit: int,
                cover: Callable[[list[Frame]], list[Frame]], named: Sequence[DetectedItem] = (),
                known: Sequence[str] = ()) -> list[DetectedItem]:
        """``cover`` returns the frames with the faces of possible children blacked out. ``named`` are the logos
        already reported and ``known`` their names and lettering, with the channel's own brands."""
        from PIL import Image

        self.readings = 0
        if not frames:
            return []
        with Image.open(frames[0].path) as picture:
            looks = choose_looks(frames, people, limit, picture.size)
        if not looks:
            return []
        used = sorted({look.frame.index: look.frame for look in looks}.values(), key=lambda f: f.index)
        covered = {f.index: f for f in cover(used)}
        looks = [replace(look, frame=covered[look.frame.index]) for look in looks]
        badges = find_badges(looks, people, self._backend, [b for item in named for b in item.boxes])
        texts = [""] * len(badges)
        if self._read is not None and badges:
            texts = self._read([(b.frame.path, b.box) for b in badges])
            self.readings = len(badges)
        by_wearer: dict[int, list[tuple[Badge, str]]] = {}
        for badge, text in zip(badges, texts, strict=True):
            if not is_known_wording(text, known):
                by_wearer.setdefault(badge.person, []).append((badge, text))
        times = [f.timestamp_s for f in frames]
        return [_item(people[i], found, sum(look.person == i for look in looks), times)
                for i, found in sorted(by_wearer.items())]


def _item(wearer: PersonCandidate, found: list[tuple[Badge, str]], looks: int,
          frame_times: list[float]) -> DetectedItem:
    found = sorted(found, key=lambda pair: pair[0].box.t_s)
    boxes = [badge.box for badge, _ in found]
    texts = list(dict.fromkeys(text for _, text in found if text))
    seen_at = sorted({badge.frame.timestamp_s for badge, _ in found})
    until = [next(iter(frame_times[bisect_right(frame_times, t):][:1]), t) for t in seen_at]
    return DetectedItem(
        label="Unidentified badge or logo on clothing", finding_type=FindingType.LOGO,
        confidence=min(1.0, max(badge.score for badge, _ in found)),
        appearances=[TimeRange(start_s=t, end_s=min(end, t + MAX_GAP_S))
                     for t, end in zip(seen_at, until, strict=True)],
        boxes=boxes, max_frame_share=round(max(b.w * b.h for b in boxes), 4),
        attributes={"brand_kind": BADGE_KIND, "wearer": wearer.track_id},
        evidence=[Evidence(kind="logo_model", detail=(
            f"Something that looks like a badge or logo was seen in {len(seen_at)} of {looks} close looks at this "
            "person's clothing, spread through the programme. It may be on screen whenever they are."
            + (" Lettering read on it, possibly wrongly: " + "; ".join(f'"{t}"' for t in texts[:3]) + "."
               if texts else "")))])
