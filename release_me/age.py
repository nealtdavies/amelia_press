"""Is this person clearly an adult, clearly a child, or in doubt? Decided on our own servers.

A face classifier trained on FairFace gives nine age groups (0-2, 3-9, 10-19, 20-29 ... 70+). One
face is a poor guide: the model's published accuracy is 59% per image, and it calls many teenagers
"20-29" (recall 0.42 for the 10-19 group). So a person is judged on several clear faces from
different moments, using the averaged probability of being under 20 rather than the most likely
group, and the rule is lopsided on purpose: calling a child an adult is the expensive mistake.

* Clearly young, if the averaged chance of being under 20 is at least one half (HSE-01, full child rules).
* ``ADULT`` only if that chance is small, at least half the weight is on **30 or over**, and enough
  clear faces agree. Being "20-29" is not enough, because that is what the model calls teenagers. This
  is the idea behind the UK's Challenge 25: ask, unless someone is comfortably past the limit.
* Anything between is ``AGE_CHECK`` (HSE-04): one flag to confirm age, face covered meanwhile. It is a
  warning for someone who looks young, and a quiet note for someone who looks to be in their twenties.

The last rule cannot simply be loosened. On 700 FairFace test pictures of people aged 10 to 19, accepting
an under-20 chance of 0.10 as "adult" would pass 14% of them; the rule above passes 5% (docs/FACES.md).

The limits were set on four broadcast programmes, judged by eye (docs/FACES.md): an earlier rule that
used only the under-20 chance called a teenage boy (0.16) and a group of schoolboys (0.16) adults.
With this rule every clearly young person was caught and none was called an adult.

The groups split at 20, not 18, so 18- and 19-year-olds are flagged for an age check. That errs the
safe way. The model cannot tell 15 from 17; it is a prompt to check paperwork, never proof of age.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from .models import AgeBand

AGE_MODEL = "fairface_age_vit.onnx"
# (lowest, highest) age of each output of the model, in the order of its published id2label.
AGE_GROUPS: tuple[tuple[int, int], ...] = (
    (0, 2), (3, 9), (10, 19), (20, 29), (30, 39), (40, 49), (50, 59), (60, 69), (70, 100))
UNDER_20 = slice(0, 3)
UNDER_10 = slice(0, 2)
OVER_30 = slice(4, 9)

MAX_FACES_PER_PERSON = 12
MIN_FACES_FOR_ADULT = 3
ADULT_MAX_UNDER_20 = 0.16
ADULT_MIN_OVER_30 = 0.50
YOUNG_MIN_UNDER_20 = 0.50
# Among those to check, how prominent the request is. Below this they look like someone in their twenties.
LOOKS_YOUNG_MIN_UNDER_20 = 0.10
FACE_MARGIN = 0.25  # context kept around the detector's box, as FairFace's own crops have


class AgeBackend(Protocol):
    def group_probabilities(self, faces: list[np.ndarray]) -> np.ndarray:
        """(N, 9) probabilities for N BGR face pictures, in ``AGE_GROUPS`` order."""


@dataclass(frozen=True)
class AgeEstimate:
    band: AgeBand
    low: int | None
    high: int | None
    under_20: float  # averaged probability
    faces: int


def crop_face(image: np.ndarray, face: np.ndarray, margin: float = FACE_MARGIN) -> np.ndarray:
    """A square crop around the detector's ``x, y, w, h``, with ``margin`` on each side."""
    x, y, w, h = (float(v) for v in face[:4])
    half = max(w, h) * (0.5 + margin)
    cx, cy = x + w / 2, y + h / 2
    height, width = image.shape[:2]
    x0, x1 = int(max(0, cx - half)), int(min(width, cx + half))
    y0, y1 = int(max(0, cy - half)), int(min(height, cy + half))
    return image[y0:y1, x0:x1]


def pick_spread(items: list[int], limit: int = MAX_FACES_PER_PERSON) -> list[int]:
    """Up to ``limit`` items spread evenly over the list, so one shot cannot decide an age."""
    if len(items) <= limit:
        return items
    return [items[round(k * (len(items) - 1) / (limit - 1))] for k in range(limit)]


def judge(probabilities: np.ndarray, clear_faces: int) -> AgeEstimate:
    """One person's age from the (N, 9) probabilities of N of their faces, ``clear_faces`` of them clear."""
    n = len(probabilities)
    if n == 0:
        return AgeEstimate(AgeBand.UNKNOWN, None, None, 1.0, 0)
    mean = probabilities.mean(axis=0)
    under_20 = float(mean[UNDER_20].sum())
    if under_20 >= YOUNG_MIN_UNDER_20:
        group = int(np.argmax(mean[UNDER_20]))
        low, high = AGE_GROUPS[group]
        band = AgeBand.UNDER_16 if float(mean[UNDER_10].sum()) >= YOUNG_MIN_UNDER_20 else AgeBand.UNKNOWN
        return AgeEstimate(band, low, high, under_20, n)
    adult_group = 3 + int(np.argmax(mean[3:]))
    if (under_20 <= ADULT_MAX_UNDER_20 and clear_faces >= MIN_FACES_FOR_ADULT
            and float(mean[OVER_30].sum()) >= ADULT_MIN_OVER_30):
        return AgeEstimate(AgeBand.ADULT, AGE_GROUPS[adult_group][0], AGE_GROUPS[adult_group][1], under_20, n)
    return AgeEstimate(AgeBand.AGE_CHECK, AGE_GROUPS[2][0], AGE_GROUPS[adult_group][1], under_20, n)


class OnnxAgeBackend:
    """``onnx-community/fairface_age_image_detection-ONNX`` (Apache-2.0), run with ONNX Runtime."""

    def __init__(self, model_dir: Path) -> None:
        import cv2

        self._path = model_dir / AGE_MODEL
        if not self._path.is_file():
            raise FileNotFoundError(f"Age model missing: {self._path}")
        self._cv2 = cv2

    @cached_property
    def _session(self) -> Any:
        """Loaded when a scan first needs it: the website holds this object but never scans."""
        import onnxruntime

        return onnxruntime.InferenceSession(str(self._path), providers=["CPUExecutionProvider"])

    def group_probabilities(self, faces: list[np.ndarray]) -> np.ndarray:
        if not faces:
            return np.empty((0, len(AGE_GROUPS)))
        # Published preprocessing: 224 x 224 bilinear, RGB, 0..1, then mean 0.5 and std 0.5.
        pictures = np.stack([
            self._cv2.resize(self._cv2.cvtColor(face, self._cv2.COLOR_BGR2RGB), (224, 224),
                             interpolation=self._cv2.INTER_LINEAR) for face in faces])
        batch = ((pictures / 255.0 - 0.5) / 0.5).transpose(0, 3, 1, 2).astype(np.float32)
        logits = self._session.run(["logits"], {"pixel_values": batch})[0]
        exp = np.exp(logits - logits.max(axis=1, keepdims=True))
        return exp / exp.sum(axis=1, keepdims=True)
