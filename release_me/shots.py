"""Screenshots for the PDF: the frame where a finding appears, with the detection outlined.

Each sampled frame is already on disk (``frames/frame_NNNNNN.jpg``). For a finding with
detection boxes we use the frame where its largest box was seen and draw every box the
finding has in that frame, in the category's colour. A finding with no boxes (a spoken fact,
say) falls back to its thumbnail frame with nothing drawn. Music has no picture.

Children. Every detected face of a finding in the Children category, and of anyone whose age
still has to be confirmed (HSE-04), is blacked out in every picture, whichever finding
the picture belongs to, so a child cannot appear in the background of a logo's screenshot. A
Children finding with no box to black out gets no picture at all. Only detected faces can be
covered: a face the detector missed is not.

Pictures are shrunk for print and returned as ``data:`` URIs so the PDF never loads anything
from outside.
"""

from __future__ import annotations

import base64
import io
from bisect import bisect_left
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw

from .masking import mask_rect
from .models import Box, Finding, FindingType, Report, Severity
from .review import Bucket, Category, ReviewState

MAX_SHOTS = 250  # a 3-hour show can have thousands of findings; a PDF of them would be unusable
SHOT_WIDTH_PX = 480
# Cards on the sign-off page: a close-up a reviewer can judge at a glance, with enough around it to place it.
CARD_WIDTH_PX = 400
CARD_ASPECT = 4 / 3
FACE_ROOM = 2.6  # the picture is this many times the height of the face
ITEM_ROOM = 1.8
MIN_CLOSE_UP = 0.3  # of the frame's height: closer than this is only blur
WHOLE_FRAME_SHARE = 0.5  # a finding that fills this much of the frame is shown whole
JPEG_QUALITY = 70
CATEGORY_RGB: dict[Category, tuple[int, int, int]] = {
    Category.LOGOS: (222, 172, 79), Category.UNIDENTIFIED: (217, 123, 181), Category.PEOPLE: (90, 149, 217),
    Category.CHILDREN: (231, 133, 138), Category.ARTWORK: (168, 136, 223),
    Category.AUDIO: (80, 185, 169), Category.PLACES: (164, 170, 180), Category.FACTS: (164, 170, 180),
}


@dataclass(frozen=True)
class CloseUp:
    """Where to cut a card's picture from a frame. Everything is a share: of the frame, then of the cut-out."""

    frame_index: int
    area: tuple[float, float, float, float]  # left, top, width, height
    mark: tuple[float, float, float, float] | None  # the thing itself, where it needs pointing out


@dataclass(frozen=True)
class Shot:
    frame_index: int
    time_s: float | None  # None when only a thumbnail is known
    boxes: tuple[Box, ...]


@dataclass(frozen=True)
class ShotSet:
    images: dict[str, str]  # finding id -> data URI
    captions: dict[str, str]
    eligible: int  # findings that have a picture to show
    omitted: int  # of those, left out by MAX_SHOTS


def frame_path(frames_dir: Path, index: int) -> Path:
    return frames_dir / f"frame_{index + 1:06d}.jpg"


def _nearest(times: list[float], t: float) -> int:
    i = bisect_left(times, t)
    if i == 0:
        return 0
    if i == len(times):
        return len(times) - 1
    return i if times[i] - t < t - times[i - 1] else i - 1


def pick_shot(finding: Finding, frame_times: list[float]) -> Shot | None:
    """The frame to show for a finding, or None if there is no picture for it."""
    if finding.boxes and frame_times:
        largest = max(finding.boxes, key=lambda b: b.w * b.h)
        index = _nearest(frame_times, largest.t_s)
        here = tuple(b for b in finding.boxes if _nearest(frame_times, b.t_s) == index)
        return Shot(index, frame_times[index], here)
    thumb = finding.attributes.get("thumbnail_frame", "")
    if thumb.isdigit():
        index = int(thumb)
        known = frame_times[index] if index < len(frame_times) else None
        return Shot(index, known, ())
    return None


def close_up(finding: Finding, frame_times: list[float], aspect: float) -> CloseUp | None:
    """The part of the scan's clearest frame that shows the finding, for its card on the sign-off page."""
    shot = pick_shot(finding, frame_times)
    thumb = finding.attributes.get("thumbnail_frame", "")
    if thumb.isdigit() and frame_times and int(thumb) < len(frame_times):
        here = tuple(b for b in finding.boxes if _nearest(frame_times, b.t_s) == int(thumb))
        if here or shot is None:
            shot = Shot(int(thumb), frame_times[int(thumb)], here)
    if shot is None:
        return None
    subject = max(shot.boxes, key=lambda b: b.w * b.h, default=None)
    if subject is None or subject.w * subject.h >= WHOLE_FRAME_SHARE:
        return CloseUp(shot.frame_index, (0.0, 0.0, 1.0, 1.0), None)
    person = finding.finding_type is FindingType.PERSON
    # Tall enough to hold the subject both ways round, with room around it.
    fit = max(subject.h, subject.w * aspect / CARD_ASPECT)
    height = min(1.0, max(MIN_CLOSE_UP, fit * (FACE_ROOM if person else ITEM_ROOM)))
    width = min(1.0, max(subject.w, height * CARD_ASPECT / aspect))  # a wide banner is shown whole, not cut to the card
    left = min(max(subject.x + subject.w / 2 - width / 2, 0.0), 1 - width)
    top = min(max(subject.y + subject.h / 2 - height / 2, 0.0), 1 - height)
    mark = None if person else ((subject.x - left) / width, (subject.y - top) / height,
                                subject.w / width, subject.h / height)
    return CloseUp(shot.frame_index, (left, top, width, height), mark)


def crop_frame(path: Path, area: tuple[float, float, float, float]) -> bytes:
    """``area`` (left, top, width, height, each a share of the frame) as a small JPEG."""
    left, top, width, height = area
    with Image.open(path) as source:
        w, h = source.size
        box = (round(left * w), round(top * h), round(min(1.0, left + width) * w), round(min(1.0, top + height) * h))
        image = source.convert("RGB").crop((box[0], box[1], max(box[2], box[0] + 1), max(box[3], box[1] + 1)))
    image.thumbnail((CARD_WIDTH_PX, CARD_WIDTH_PX), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return out.getvalue()


def render_shot(path: Path, boxes: tuple[Box, ...], rgb: tuple[int, int, int],
                redact: tuple[Box, ...] = ()) -> bytes:
    """A JPEG of the frame at print size with each box outlined (dark under bright, so it
    reads on any picture) and each ``redact`` box filled solid black before anything else is
    drawn, at full resolution, so no face detail survives the resize. The original frame file
    is never modified."""
    with Image.open(path) as source:
        image = source.convert("RGB")
    draw = ImageDraw.Draw(image)
    width, height = image.size
    for box in redact:
        draw.rectangle(mask_rect(box, width, height), fill=(0, 0, 0))
    thick = max(2, round(width / 220))
    for box in boxes:
        rect = (box.x * width, box.y * height, (box.x + box.w) * width, (box.y + box.h) * height)
        draw.rectangle(rect, outline=(20, 20, 20), width=thick + 2)
        draw.rectangle(rect, outline=rgb, width=thick)
    if width > SHOT_WIDTH_PX:
        image = image.resize((SHOT_WIDTH_PX, round(height * SHOT_WIDTH_PX / width)), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return out.getvalue()


def hide_face(finding: Finding, state: ReviewState) -> bool:
    """A child, or someone whose age still has to be confirmed (HSE-04)."""
    return (state.categories[finding.finding_id] is Category.CHILDREN
            or any(f.rule_id == "HSE-04" for f in finding.flags))


def _children_boxes(report: Report, state: ReviewState) -> dict[int, list[Box]]:
    """Every face box that must be hidden, keyed by the frame it was seen in."""
    by_frame: dict[int, list[Box]] = {}
    if not report.frame_times:
        return by_frame
    for finding in report.findings:
        if hide_face(finding, state):
            for box in finding.boxes:
                by_frame.setdefault(_nearest(report.frame_times, box.t_s), []).append(box)
    return by_frame


def _priority(finding: Finding, state: ReviewState) -> tuple[int, int, int, float]:
    """Smaller sorts first: children, then high-severity flags, then anything unresolved."""
    return (
        0 if state.categories[finding.finding_id] is Category.CHILDREN else 1,
        0 if any(f.severity is Severity.HIGH for f in finding.flags) else 1,
        0 if state.buckets[finding.finding_id] is not Bucket.CLEARED else 1,
        finding.appearances[0].start_s if finding.appearances else 0.0,
    )


def _hms(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def build_shots(report: Report, state: ReviewState, frames_dir: Path | None,
                limit: int = MAX_SHOTS) -> ShotSet:
    if frames_dir is None:
        return ShotSet({}, {}, 0, 0)
    covered = _children_boxes(report, state)
    candidates: list[tuple[Finding, Shot]] = []
    for finding in report.findings:
        shot = pick_shot(finding, report.frame_times)
        if shot is None or not frame_path(frames_dir, shot.frame_index).is_file():
            continue
        if hide_face(finding, state) and not shot.boxes:
            continue  # nothing to black out, so nothing is printed
        candidates.append((finding, shot))
    candidates.sort(key=lambda pair: _priority(pair[0], state))
    images: dict[str, str] = {}
    captions: dict[str, str] = {}
    for finding, shot in candidates[:limit]:
        category = state.categories[finding.finding_id]
        redact = tuple(covered.get(shot.frame_index, ()))
        jpeg = render_shot(frame_path(frames_dir, shot.frame_index), shot.boxes, CATEGORY_RGB[category], redact)
        images[finding.finding_id] = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
        when = f"frame at {_hms(shot.time_s)}" if shot.time_s is not None else "frame near first appearance"
        notes = ["detection outlined"] if shot.boxes else []
        if redact:
            notes.append("possible under-18 faces blacked out")
        captions[finding.finding_id] = ", ".join([when, *notes])
    return ShotSet(images, captions, len(candidates), max(0, len(candidates) - limit))
