"""Self-hosted face detection, tracking-by-clustering and release matching.

Runs on the worker's CPU at no per-call cost, replacing per-minute video face
APIs. Paid public-figure recognition is then called once per *person*
(cluster representative), not once per frame or minute.

Models (OpenCV Zoo, download at deploy time; Git LFS):
  * YuNet face detector  — MIT licence
    https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet
  * SFace face recogniser — Apache-2.0 licence
    https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface
API usage follows OpenCV's ``cv.FaceDetectorYN`` / ``cv.FaceRecognizerSF`` and
the reference wrappers in opencv_zoo (``yunet.py``, ``sface.py``), including
the published cosine same-person threshold of 0.363.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np

from ..age import AgeBackend, AgeEstimate, crop_face, judge, pick_spread
from ..face_grouping import MIN_CLEAR_WIDTH, Sighting, group_sightings
from ..models import AgeBand, Box, Frame, PersonCandidate, ReleaseRecord, TimeRange

log = logging.getLogger(__name__)

SFACE_COSINE_THRESHOLD = 0.363  # opencv_zoo face_recognition_sface/sface.py
YUNET_MODEL = "face_detection_yunet_2023mar.onnx"
SFACE_MODEL = "face_recognition_sface_2021dec.onnx"
APPEARANCE_GAP_S = 2.5
MIN_FACE_SCORE = 0.9  # opencv_zoo demo default confThreshold


class FaceBackend(Protocol):
    def detect(self, image: np.ndarray) -> np.ndarray:
        """Return an (N, 15) array: box x,y,w,h, 5 landmarks, score (YuNet layout)."""

    def embed(self, image: np.ndarray, face: np.ndarray) -> np.ndarray:
        """Return a 1-D feature vector for one detected face."""

    def load(self, path: str) -> np.ndarray | None: ...


class CelebrityClient(Protocol):
    """Paid public-figure lookup, called once per person. Returns (name, 0..1) or None."""

    def recognise(self, image: np.ndarray) -> tuple[str, float] | None: ...


class OpenCVFaceBackend:
    def __init__(self, model_dir: Path) -> None:
        import cv2  # local import: optional dependency

        self._cv2 = cv2
        yunet, sface = model_dir / YUNET_MODEL, model_dir / SFACE_MODEL
        for p in (yunet, sface):
            if not p.is_file():
                raise FileNotFoundError(f"Face model missing: {p}")
        self._detector = cv2.FaceDetectorYN.create(
            model=str(yunet), config="", input_size=(320, 320),
            score_threshold=MIN_FACE_SCORE, nms_threshold=0.3, top_k=5000,
        )
        self._recogniser = cv2.FaceRecognizerSF.create(model=str(sface), config="")

    def load(self, path: str) -> np.ndarray | None:
        return self._cv2.imread(path)

    def detect(self, image: np.ndarray) -> np.ndarray:
        h, w = image.shape[:2]
        self._detector.setInputSize((w, h))
        _, faces = self._detector.detect(image)
        return np.empty((0, 15)) if faces is None else faces

    def embed(self, image: np.ndarray, face: np.ndarray) -> np.ndarray:
        aligned = self._recogniser.alignCrop(image, face)
        return self._recogniser.feature(aligned).flatten()


class FaceSpotter:
    """Is there a face in this small picture? Used to keep photographs of people on our own servers.

    Set to err towards "yes": a lower score is accepted than for identifying anyone, and small pictures
    are enlarged first, because a face missed here would be sent out.
    """

    MIN_SCORE = 0.5
    MIN_SIDE_PX = 480

    def __init__(self, model_dir: Path) -> None:
        import cv2

        self._cv2 = cv2
        self._detector = cv2.FaceDetectorYN.create(
            model=str(model_dir / YUNET_MODEL), config="", input_size=(320, 320),
            score_threshold=self.MIN_SCORE, nms_threshold=0.3, top_k=50)

    def __call__(self, image: np.ndarray) -> bool:
        scale = max(1.0, self.MIN_SIDE_PX / max(image.shape[:2]))
        larger = self._cv2.resize(image, None, fx=scale, fy=scale, interpolation=self._cv2.INTER_LINEAR)
        for picture in (image, larger):
            self._detector.setInputSize((picture.shape[1], picture.shape[0]))
            _, faces = self._detector.detect(picture)
            if faces is not None and len(faces):
                return True
        return False


def _box(face: np.ndarray, image: np.ndarray, t_s: float) -> Box:
    """Normalise a YuNet row's pixel box ``[x, y, w, h, ...]`` to frame fractions,
    clipped to the frame (YuNet can return boxes that overhang the edge)."""
    img_h, img_w = image.shape[:2]
    x0 = min(max(float(face[0]) / img_w, 0.0), 1.0)
    y0 = min(max(float(face[1]) / img_h, 0.0), 1.0)
    x1 = min(max(float(face[0] + face[2]) / img_w, 0.0), 1.0)
    y1 = min(max(float(face[1] + face[3]) / img_h, 0.0), 1.0)
    return Box(t_s=t_s, x=round(x0, 4), y=round(y0, 4),
               w=round(x1 - x0, 4), h=round(y1 - y0, 4))


def _unit(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n else v


def cosine_to_score(cos: float, threshold: float = SFACE_COSINE_THRESHOLD) -> float:
    """Map raw cosine to 0..1: 0.5 at the published threshold, 1.0 at identical.

    Uncalibrated piecewise-linear mapping; to be replaced by a calibrated curve
    from the labelled validation set (ARCHITECTURE.md §6).
    """
    if cos >= threshold:
        return min(1.0, 0.5 + 0.5 * (cos - threshold) / (1 - threshold))
    return max(0.0, 0.5 * cos / threshold)


@dataclass
class _Seen:
    """One detected face, with where and when it was seen."""

    frame_index: int
    t_s: float
    box: Box
    score: float
    face: np.ndarray  # the detector's row, kept so the best face can be cropped later


def _ranges(ts: list[float]) -> list[TimeRange]:
    ts = sorted(ts)
    out: list[TimeRange] = []
    for t in ts:
        if out and t - out[-1].end_s <= APPEARANCE_GAP_S:
            out[-1].end_s = t
        else:
            out.append(TimeRange(start_s=t, end_s=t))
    return out


class LocalFaceProvider:
    name = "local-faces"

    def __init__(self, backend: FaceBackend, celebrity: CelebrityClient | None = None,
                 age: AgeBackend | None = None) -> None:
        self._backend = backend
        self._age = age  # None: no age is estimated and everyone stays a possible minor (fail-safe)
        self._celebrity = celebrity
        self._frames: dict[int, Frame] = {}
        self._best: dict[str, tuple[int, np.ndarray]] = {}

    def _reference_embeddings(self, references: list[ReleaseRecord]) -> dict[str, np.ndarray]:
        out: dict[str, np.ndarray] = {}
        for ref in references:
            if not ref.reference_image:
                continue
            img = self._backend.load(ref.reference_image)
            if img is None:
                continue
            faces = self._backend.detect(img)
            if len(faces):
                largest = max(faces, key=lambda f: f[2] * f[3])
                out[ref.release_id] = _unit(self._backend.embed(img, largest))
        return out

    def analyse(self, frames: list[Frame], references: list[ReleaseRecord]) -> list[PersonCandidate]:
        self._frames = {f.index: f for f in frames}
        seen: list[_Seen] = []
        sightings: list[Sighting] = []
        for frame in frames:
            img = self._backend.load(frame.path)
            if img is None:
                continue
            for face in self._backend.detect(img):
                score = float(face[-1])
                clear = score >= MIN_FACE_SCORE and float(face[2]) / img.shape[1] >= MIN_CLEAR_WIDTH
                vec = _unit(self._backend.embed(img, face))
                if not np.all(np.isfinite(vec)) or not vec.any():
                    log.warning("frame %d: a face gave an unusable fingerprint and was skipped", frame.index)
                    continue
                sightings.append(Sighting(frame.index, vec, clear))
                seen.append(_Seen(frame.index, frame.timestamp_s, _box(face, img, frame.timestamp_s), score, face))

        refs = self._reference_embeddings(references)
        groups = group_sightings(sightings, SFACE_COSINE_THRESHOLD)
        people: list[PersonCandidate] = []
        self._best = {}
        for i, group in enumerate(sorted(groups, key=lambda g: min(seen[m].t_s for m in g.members)), start=1):
            track = f"track-{i}"
            members = sorted(group.members, key=lambda m: seen[m].t_s)
            best = max(members, key=lambda m: (sightings[m].clear, seen[m].score))
            self._best[track] = (seen[best].frame_index, seen[best].face)
            trusted = [m for m in members if sightings[m].clear] or members
            centroid = _unit(np.sum([sightings[m].vec for m in trusted], axis=0))
            boxes = [seen[m].box for m in members]
            age = self._estimate_age([seen[m] for m in trusted], group.clear_members)
            people.append(PersonCandidate(
                track_id=track,
                appearances=_ranges([seen[m].t_s for m in members]),
                thumbnail_frame=seen[best].frame_index,
                boxes=boxes,
                max_frame_share=round(max(b.w * b.h for b in boxes), 4),
                sightings=len(members),
                clear_sightings=group.clear_members,
                age_band=age.band if age else AgeBand.UNKNOWN,
                estimated_age_low=age.low if age else None,
                estimated_age_high=age.high if age else None,
                reference_similarity={
                    rid: round(cosine_to_score(float(np.dot(centroid, emb))), 4)
                    for rid, emb in refs.items()
                },
            ))
        return people

    def _estimate_age(self, faces: list[_Seen], clear: int) -> AgeEstimate | None:
        """Age from up to twelve faces spread over the programme, on our own servers (CHD-08)."""
        if self._age is None:
            return None
        crops = []
        for k in pick_spread(list(range(len(faces)))):
            image = self._backend.load(self._frames[faces[k].frame_index].path)
            if image is not None:
                crops.append(crop_face(image, faces[k].face))
        return judge(self._age.group_probabilities(crops), clear)

    def lookup_public_figures(self, people: list[PersonCandidate], limit: int) -> int:
        """Call the paid celebrity API for up to ``limit`` people; returns calls made."""
        if self._celebrity is None or limit <= 0:
            return 0
        calls = 0
        for person in people:
            if calls >= limit:
                break
            frame_index, face = self._best[person.track_id]
            img = self._backend.load(self._frames[frame_index].path)
            if img is None:
                continue
            x, y, w, h = (max(0, int(v)) for v in face[:4])
            result = self._celebrity.recognise(img[y:y + h, x:x + w])
            calls += 1
            if result:
                person.public_figure_name, person.public_figure_confidence = result
        return calls
