"""The photograph on a release form: finding it, and keeping every face on a form on this server.

The photo is what a scan matches faces against, so it is cut out and kept beside the form. A form that has to be read
by a picture service has its faces painted over first: the reading needs only the words, and the person on it may be a
child (CHD-08).
"""

from __future__ import annotations

import io
from collections.abc import Callable, Sequence
from typing import Any

from PIL import Image, ImageDraw, ImageOps

# A picture (BGR array) -> every face on it, as [x, y, width, height, score] rows in its own pixels.
FaceFinder = Callable[[Any], Sequence[Any]]

SURE_SCORE = 0.8  # how sure the finder must be before a face is used to identify someone
PHOTO_MARGIN = 0.5  # room kept around the face, as a share of its size, so that it is found again
PHOTO_SIDE_PX = 480
COVER_MARGIN = 0.35
SECOND_FACE_SHARE = 0.5  # another face at least this wide, against the largest, means a photo of more than one person


class PhotoError(ValueError):
    """Why a photograph cannot be used, in words for the person who added it."""


def _open(picture: bytes) -> Image.Image:
    with Image.open(io.BytesIO(picture)) as image:
        return ImageOps.exif_transpose(image).convert("RGB")


def _jpeg(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "JPEG", quality=92)
    return out.getvalue()


def _faces(image: Image.Image, find: FaceFinder, min_score: float) -> list[tuple[float, float, float, float]]:
    """Boxes of the faces on a picture, the widest first."""
    import numpy as np

    rows = find(np.ascontiguousarray(np.asarray(image)[:, :, ::-1]))
    boxes = [(float(r[0]), float(r[1]), float(r[2]), float(r[3])) for r in rows if float(r[-1]) >= min_score]
    return sorted(boxes, key=lambda b: b[2], reverse=True)


def _around(box: tuple[float, float, float, float], margin: float, image: Image.Image) -> tuple[int, int, int, int]:
    x, y, w, h = box
    pad = margin * max(w, h)
    return (max(0, int(x - pad)), max(0, int(y - pad)),
            min(image.width, int(x + w + pad)), min(image.height, int(y + h + pad)))


def _portrait(image: Image.Image, box: tuple[float, float, float, float]) -> bytes:
    cut = image.crop(_around(box, PHOTO_MARGIN, image))
    cut.thumbnail((PHOTO_SIDE_PX, PHOTO_SIDE_PX))
    return _jpeg(cut)


def largest_portrait(pages: Sequence[bytes], find: FaceFinder) -> bytes | None:
    """The person's photo as printed or stuck on a form: the largest face on any page."""
    best: tuple[float, Image.Image, tuple[float, float, float, float]] | None = None
    for page in pages:
        image = _open(page)
        for box in _faces(image, find, SURE_SCORE):
            if best is None or box[2] > best[0]:
                best = (box[2], image, box)
    return _portrait(best[1], best[2]) if best else None


def single_portrait(picture: bytes, find: FaceFinder) -> bytes:
    """A photo added on its own, which has to show one person."""
    try:
        image = _open(picture)
    except (OSError, Image.DecompressionBombError) as exc:
        raise PhotoError("That photo could not be opened. Use a JPEG or PNG picture.") from exc
    boxes = _faces(image, find, SURE_SCORE)
    if not boxes:
        raise PhotoError("No face was found in that photo. Use a clear picture of their face.")
    if len(boxes) > 1 and boxes[1][2] >= SECOND_FACE_SHARE * boxes[0][2]:
        raise PhotoError("That photo has more than one face. Use a picture of just this person.")
    return _portrait(image, boxes[0])


def cover_faces(picture: bytes, find: FaceFinder) -> bytes:
    """The same picture with every face, and anything that might be one, painted over."""
    image = _open(picture)
    draw = ImageDraw.Draw(image)
    for box in _faces(image, find, 0.0):
        draw.rectangle(_around(box, COVER_MARGIN, image), fill=(0, 0, 0))
    return _jpeg(image)


def private_reader(read: Callable[[bytes], str], find: FaceFinder) -> Callable[[bytes], str]:
    """A page reader that is never shown a face."""
    return lambda picture: read(cover_faces(picture, find))
