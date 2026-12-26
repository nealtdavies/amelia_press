"""Self-hosted face detection, tracking-by-clustering and release matching.

Runs on the worker's CPU at no per-call cost, replacing per-minute video face
APIs. Paid public-figure recognition is then called once per *person*
(cluster representative), not once per frame or minute.

Models (OpenCV Zoo, download at deploy time; Git LFS):
  * YuNet face detector  — MIT licence
    https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet
  * SFace face recogniser — Apache-2.0 licence
    https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface
  * eDifFIQA(T) face clarity score — CC-BY-4.0 licence
    https://github.com/opencv/opencv_zoo/tree/main/models/face_image_quality_assessment_ediffiqa
API usage follows OpenCV's ``cv.FaceDetectorYN`` / ``cv.FaceRecognizerSF`` and
the reference wrappers in opencv_zoo (``yunet.py``, ``sface.py``, ``ediffiqa.py``), including
the published cosine same-person threshold of 0.363.

Each frame is searched twice, at its own size and reduced: YuNet is made for faces up to about
300 pixels wide (its README), so it misses close-ups in a full-size HD frame.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from threading import Lock
from typing import Any, Protocol

import numpy as np

from ..age import AgeBackend, AgeEstimate, crop_face, judge, pick_spread
from ..camera_shots import SAME_SHOT_GAP_S
from ..face_grouping import MAX_MERGE_THRESHOLD, Sighting, group_sightings, link_runs, most_alike_pair, overlap
from ..models import AgeBand, Box, Frame, PersonCandidate, ReleaseRecord, TimeRange

log = logging.getLogger(__name__)

SFACE_COSINE_THRESHOLD = 0.363  # opencv_zoo face_recognition_sface/sface.py
YUNET_MODEL = "face_detection_yunet_2023mar.onnx"
SFACE_MODEL = "face_recognition_sface_2021dec.onnx"
CLARITY_MODEL = "ediffiqa_tiny_jun2024.onnx"
APPEARANCE_GAP_S = 2.5
# A detection scoring this much is a face. The detector's demo default is 0.9; other users report it missing
# plain faces there, and on the test programmes every sample checked at 0.8 or more was a real face.
MIN_FACE_SCORE = 0.8
MIN_POSSIBLE_FACE_SCORE = 0.5  # might be a face: never reported, but covered before a frame is sent out
MIN_CLARITY = 0.35  # clear enough to say who it is; the model's README puts good portraits above 0.5
REDUCED_WIDTH_PX = 640  # second search, for close-ups
SAME_FACE_OVERLAP = 0.3  # the detector's own setting for two boxes on one face


LOOK_ALIKE_NOTICE = (
    "Some people seen together in this programme look too alike for the software to tell apart reliably, which "
    "happens most with young brothers and sisters. Check that each child listed is one child.")


class FaceBackend(Protocol):
    def detect(self, image: np.ndarray) -> np.ndarray:
        """Return an (N, 15) array: box x,y,w,h, 5 landmarks, score (YuNet layout).

        Includes possible faces down to ``MIN_POSSIBLE_FACE_SCORE``."""

    def embed(self, image: np.ndarray, face: np.ndarray) -> np.ndarray:
        """Return a 1-D feature vector for one detected face."""

    def clarity(self, image: np.ndarray, face: np.ndarray) -> float:
        """How usable the face is for telling who it is; higher is clearer."""

    def load(self, path: str) -> np.ndarray | None: ...


class CelebrityClient(Protocol):
    """Paid public-figure lookup, called once per person. Returns (name, 0..1) or None."""

    def recognise(self, image: np.ndarray) -> tuple[str, float] | None: ...


class OpenCVFaceBackend:
    def __init__(self, model_dir: Path) -> None:
        import cv2  # local import: optional dependency

        self._cv2 = cv2
        self._dir = model_dir
        yunet, sface, clarity = (model_dir / name for name in (YUNET_MODEL, SFACE_MODEL, CLARITY_MODEL))
        for p in (yunet, sface, clarity):
            if not p.is_file():
                raise FileNotFoundError(f"Face model missing: {p}")
        self._detectors = [cv2.FaceDetectorYN.create(
            model=str(yunet), config="", input_size=(320, 320),
            score_threshold=MIN_POSSIBLE_FACE_SCORE, nms_threshold=SAME_FACE_OVERLAP, top_k=5000,
        ) for _ in range(2)]  # one per picture size: changing a detector's size for every picture is slow

    # The two large models load when a scan first needs them: the website holds this object but never scans.
    @cached_property
    def _recogniser(self) -> Any:
        return self._cv2.FaceRecognizerSF.create(model=str(self._dir / SFACE_MODEL), config="")

    @cached_property
    def _clarity(self) -> Any:
        return self._cv2.dnn.readNetFromONNX(str(self._dir / CLARITY_MODEL))

    def load(self, path: str) -> np.ndarray | None:
        return self._cv2.imread(path)

    def detect(self, image: np.ndarray) -> np.ndarray:
        found = [self._search(self._detectors[0], image)]
        scale = REDUCED_WIDTH_PX / image.shape[1]
        if scale < 1:
            small = self._cv2.resize(image, None, fx=scale, fy=scale, interpolation=self._cv2.INTER_AREA)
            rows = self._search(self._detectors[1], small)
            rows[:, :14] /= scale
            found.append(rows)
        return merge_detections(np.vstack(found))

    @staticmethod
    def _search(detector: Any, image: np.ndarray) -> np.ndarray:
        detector.setInputSize((image.shape[1], image.shape[0]))
        _, faces = detector.detect(image)
        return np.empty((0, 15)) if faces is None else np.array(faces, dtype=float)

    def embed(self, image: np.ndarray, face: np.ndarray) -> np.ndarray:
        aligned = self._recogniser.alignCrop(image, face.astype(np.float32))
        return self._recogniser.feature(aligned).flatten().copy()

    def clarity(self, image: np.ndarray, face: np.ndarray) -> float:
        aligned = self._recogniser.alignCrop(image, face.astype(np.float32))
        rgb = self._cv2.cvtColor(aligned, self._cv2.COLOR_BGR2RGB).astype(np.float32)
        self._clarity.setInput(((rgb / 255 - 0.5) / 0.5).transpose(2, 0, 1)[None])
        return float(self._clarity.forward().ravel()[0])


def merge_detections(rows: np.ndarray) -> np.ndarray:
    """One row per face when the same face was found at both sizes: the surest one is kept."""
    kept: list[np.ndarray] = []
    for row in rows[np.argsort(-rows[:, -1], kind="stable")]:
        if all(overlap(tuple(row[:4]), tuple(k[:4])) < SAME_FACE_OVERLAP for k in kept):
            kept.append(row)
    return np.array(kept) if kept else np.empty((0, 15))


class FaceSpotter:
    """Is there a face in this small picture? Used to keep photographs of people on our own servers.

    Set to err towards "yes": a lower score is accepted than for identifying anyone, and small pictures
    are enlarged first, because a face missed here would be sent out.
    """

    MIN_SCORE = 0.5
    MIN_SIDE_PX = 480
    SHEET_SIDES_PX = (320, 640, 1280)

    def __init__(self, model_dir: Path) -> None:
        import cv2

        self._cv2 = cv2
        self._detector = cv2.FaceDetectorYN.create(
            model=str(model_dir / YUNET_MODEL), config="", input_size=(320, 320),
            score_threshold=self.MIN_SCORE, nms_threshold=0.3, top_k=50)
        # The detector is told each picture's size before searching it, so two forms read at once must take turns:
        # otherwise one could be searched at the other's size and a face left uncovered.
        self._turn = Lock()

    def find(self, image: np.ndarray) -> list[np.ndarray]:
        """Every face on a page or photograph, as ``[x, y, width, height, score]`` rows in its own pixels.

        YuNet finds faces of about 10 to 300 pixels (opencv_zoo, models/face_detection_yunet), so a large picture is
        searched at several sizes.
        """
        longest = max(image.shape[:2])
        sides = {min(side, longest) for side in self.SHEET_SIDES_PX} | {max(longest, self.MIN_SIDE_PX)}
        rows: list[np.ndarray] = []
        for side in sorted(sides):
            scale = side / longest
            picture = image if side == longest else self._cv2.resize(image, None, fx=scale, fy=scale)
            faces = self._search(picture)
            rows.extend(np.append(face[:4] / scale, face[-1]) for face in (faces if faces is not None else []))
        return list(merge_detections(np.array(rows))) if rows else []

    def __call__(self, image: np.ndarray) -> bool:
        scale = max(1.0, self.MIN_SIDE_PX / max(image.shape[:2]))
        larger = self._cv2.resize(image, None, fx=scale, fy=scale, interpolation=self._cv2.INTER_LINEAR)
        for picture in (image, larger):
            faces = self._search(picture)
            if faces is not None and len(faces):
                return True
        return False

    def _search(self, picture: np.ndarray) -> np.ndarray | None:
        with self._turn:
            self._detector.setInputSize((picture.shape[1], picture.shape[0]))
            return self._detector.detect(picture)[1]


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
        self.unsure_faces: list[Box] = []  # possible faces from the last run, to cover before sending
        self.notices: list[str] = []

    def _reference_embeddings(self, references: list[ReleaseRecord]) -> dict[str, np.ndarray]:
        out: dict[str, np.ndarray] = {}
        for ref in references:
            if not ref.reference_image:
                continue
            img = self._backend.load(ref.reference_image)
            if img is None:
                continue
            faces = [f for f in self._backend.detect(img) if f[-1] >= MIN_FACE_SCORE]
            if faces:
                largest = max(faces, key=lambda f: f[2] * f[3])
                out[ref.release_id] = _unit(self._backend.embed(img, largest))
        return out

    def analyse(self, frames: list[Frame], references: list[ReleaseRecord]) -> list[PersonCandidate]:
        self._frames = {f.index: f for f in frames}
        seen: list[_Seen] = []
        vecs: list[np.ndarray] = []
        clarity: list[float] = []
        self.unsure_faces, self.notices = [], []
        for frame in frames:
            img = self._backend.load(frame.path)
            if img is None:
                continue
            for face in self._backend.detect(img):
                score = float(face[-1])
                box = _box(face, img, frame.timestamp_s)
                if score < MIN_FACE_SCORE:
                    self.unsure_faces.append(box)
                    continue
                vec = _unit(self._backend.embed(img, face))
                if not np.all(np.isfinite(vec)) or not vec.any():
                    log.warning("frame %d: a face gave an unusable fingerprint and was skipped", frame.index)
                    self.unsure_faces.append(box)
                    continue
                vecs.append(vec)
                clarity.append(self._backend.clarity(img, face))
                seen.append(_Seen(frame.index, frame.timestamp_s, box, score, face))
        sightings = self._sightings(frames, seen, vecs, clarity)
        clear = [i for i, s in enumerate(sightings) if s.clear]
        most_alike = most_alike_pair(np.array([sightings[i].vec for i in clear]), [sightings[i].frame for i in clear])
        if most_alike > MAX_MERGE_THRESHOLD:
            self.notices.append(LOOK_ALIKE_NOTICE)

        refs = self._reference_embeddings(references)
        groups = group_sightings(sightings, SFACE_COSINE_THRESHOLD, most_alike=most_alike)
        people: list[PersonCandidate] = []
        self._best = {}
        for i, group in enumerate(sorted(groups, key=lambda g: min(seen[m].t_s for m in g.members)), start=1):
            track = f"track-{i}"
            members = sorted(group.members, key=lambda m: seen[m].t_s)
            best = max(members, key=lambda m: (sightings[m].clear, sightings[m].quality))
            self._best[track] = (seen[best].frame_index, seen[best].face)
            trusted = [m for m in members if sightings[m].clear] or members
            centroid = _unit(np.sum([sightings[m].vec * max(sightings[m].quality, 1e-3) for m in trusted], axis=0))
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
                under_20_chance=round(min(1.0, age.under_20), 4) if age and age.faces else None,
                reference_similarity={
                    rid: round(cosine_to_score(float(np.dot(centroid, emb))), 4)
                    for rid, emb in refs.items()
                },
            ))
        return people

    @staticmethod
    def _sightings(frames: list[Frame], seen: list[_Seen], vecs: list[np.ndarray],
                   clarity: list[float]) -> list[Sighting]:
        """Everything the grouping needs to know about each face, including which run it is part of."""
        if not seen:
            return []
        order = {f.index: k for k, f in enumerate(frames)}
        same_shot = {k for k in range(1, len(frames))
                     if frames[k].timestamp_s - frames[k - 1].timestamp_s >= SAME_SHOT_GAP_S}
        runs = link_runs([(s.box.x, s.box.y, s.box.w, s.box.h) for s in seen], np.array(vecs),
                         [order[s.frame_index] for s in seen], same_shot)
        return [Sighting(s.frame_index, v, q >= MIN_CLARITY, q, run)
                for s, v, q, run in zip(seen, vecs, clarity, runs, strict=True)]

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
