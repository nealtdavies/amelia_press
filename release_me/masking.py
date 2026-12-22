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
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw

from .compliance import is_possible_minor
from .models import AgeBand, Box, Frame, PersonCandidate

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
    faces_masked: int
    masked_indices: frozenset[int]  # indices of the frames that had at least one face covered


def mask_frames(frames: list[Frame], people: list[PersonCandidate], out_dir: Path,
                unsure: list[Box] | None = None) -> MaskedFrames:
    """Copies of ``frames`` with every must-mask face, and every ``unsure`` box, filled black. A frame
    with neither is passed through as it is (no copy is made). The original files are never modified."""
    by_time: dict[float, list[Box]] = {}
    for person in people:
        if must_mask(person):
            for box in person.boxes:
                by_time.setdefault(round(box.t_s, TIME_KEY_DIGITS), []).append(box)
    for box in unsure or []:
        by_time.setdefault(round(box.t_s, TIME_KEY_DIGITS), []).append(box)
    out: list[Frame] = []
    faces = 0
    covered: set[int] = set()
    for frame in frames:
        boxes = by_time.get(round(frame.timestamp_s, TIME_KEY_DIGITS), [])
        if not boxes:
            out.append(frame)
            continue
        out_dir.mkdir(parents=True, exist_ok=True)
        with Image.open(frame.path) as source:
            image = source.convert("RGB")
        draw = ImageDraw.Draw(image)
        for box in boxes:
            draw.rectangle(mask_rect(box, *image.size), fill=(0, 0, 0))
        target = out_dir / f"masked_{frame.index:06d}.jpg"
        image.save(target, "JPEG", quality=MASK_JPEG_QUALITY)
        out.append(frame.model_copy(update={"path": str(target)}))
        faces += len(boxes)
        covered.add(frame.index)
    return MaskedFrames(out, faces, frozenset(covered))
