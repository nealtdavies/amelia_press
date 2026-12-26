"""Blacking out faces before a picture leaves our servers.

Compliance rule CHD-08: the face of anyone who might be under 18 is never sent to a third
party. Logo, text, landmark and web-match services do not need faces, so every frame bound
for one first has the faces of people who are **not confirmed adult** filled solid black.
"Not confirmed adult" is the same test the pipeline already uses to hold back public-figure
lookups: an age band other than adult, or any other sign of a possible minor. When the age model
(``age.py``) is not installed, no one is confirmed adult and every detected face is covered.

Possible faces the detector was not sure enough about to report are covered too, whoever they are: most
are not faces at all, but a child turned away from the camera is among them. A face the detector gave no
sign of is still sent unchanged; the report says so (docs/GOOGLE.md). The masked copies exist only for
the duration of the job.

The search for online copies is stricter: a reverse image search on a picture with a face in it is a face
search, so for that one every face found is covered, adults included (``everyone``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from PIL import Image, ImageDraw

from .compliance import is_possible_minor
from .models import AgeBand, Box, Frame, PersonCandidate
from .photos import FaceFinder

FACE_MASK_PAD = 0.25  # detection boxes are tight; cover this much extra on each side
MASK_JPEG_QUALITY = 92  # high: the masked copy is what the logo and text readers see
TIME_KEY_DIGITS = 4


def mask_rect(box: Box, width: int, height: int) -> tuple[float, float, float, float]:
    """The padded rectangle to fill, in pixels, clipped to the picture."""
    pad_x, pad_y = box.w * FACE_MASK_PAD, box.h * FACE_MASK_PAD
    return (max(0.0, box.x - pad_x) * width, max(0.0, box.y - pad_y) * height,
            min(1.0, box.x + box.w + pad_x) * width, min(1.0, box.y + box.h + pad_y) * height)


def must_mask(person: PersonCandidate) -> bool:
    """True unless the person is confirmed adult (CHD-08 fail-safe)."""
    return person.age_band is not AgeBand.ADULT or is_possible_minor(person, None)


@dataclass(frozen=True)
class MaskedFrames:
    frames: list[Frame]  # same order and timestamps as the input; paths point at masked copies
    areas_covered: int  # one face can be covered twice: once as followed through a shot, once as found again
    masked_indices: frozenset[int]  # indices of the frames that had something covered


def _found_rect(face: Sequence[float], width: int, height: int) -> tuple[float, float, float, float]:
    """``mask_rect`` for a face finder's ``[x, y, width, height, ...]`` row, which is already in pixels."""
    x, y, w, h = (float(value) for value in face[:4])
    pad_x, pad_y = w * FACE_MASK_PAD, h * FACE_MASK_PAD
    left, top = max(0.0, x - pad_x), max(0.0, y - pad_y)
    return left, top, max(left, min(float(width), x + w + pad_x)), max(top, min(float(height), y + h + pad_y))


def mask_frames(frames: list[Frame], people: list[PersonCandidate], out_dir: Path,
                unsure: list[Box] | None = None, *, everyone: bool = False,
                find: FaceFinder | None = None) -> MaskedFrames:
    """Copies of ``frames`` with every must-mask face, and every ``unsure`` box, filled black. A frame
    with neither is passed through as it is (no copy is made). The original files are never modified.

    ``everyone`` covers every person's face, whatever their age; ``find`` then looks at each picture itself for
    faces that were not followed through the programme.
    """
    by_time: dict[float, list[Box]] = {}
    for person in people:
        if everyone or must_mask(person):
            for box in person.boxes:
                by_time.setdefault(round(box.t_s, TIME_KEY_DIGITS), []).append(box)
    for box in unsure or []:
        by_time.setdefault(round(box.t_s, TIME_KEY_DIGITS), []).append(box)
    out: list[Frame] = []
    total = 0
    covered: set[int] = set()
    for frame in frames:
        boxes = by_time.get(round(frame.timestamp_s, TIME_KEY_DIGITS), [])
        if not boxes and find is None:
            out.append(frame)
            continue
        with Image.open(frame.path) as source:
            image = source.convert("RGB")
        areas = [mask_rect(box, *image.size) for box in boxes]
        if find is not None:
            pixels = np.asarray(image)[:, :, ::-1].copy()  # the finder takes BGR, as OpenCV does
            areas += [_found_rect(face, *image.size) for face in find(pixels)]
        if not areas:
            out.append(frame)
            continue
        draw = ImageDraw.Draw(image)
        for area in areas:
            draw.rectangle(area, fill=(0, 0, 0))
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / f"masked_{frame.index:06d}.jpg"
        image.save(target, "JPEG", quality=MASK_JPEG_QUALITY)
        out.append(frame.model_copy(update={"path": str(target)}))
        total += len(areas)
        covered.add(frame.index)
    return MaskedFrames(out, total, frozenset(covered))
