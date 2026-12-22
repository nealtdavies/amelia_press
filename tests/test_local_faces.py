"""Local face pipeline logic, tested with a fake backend (real ONNX weights are
fetched at deploy time). The OpenCV API surface itself is checked separately."""

from pathlib import Path

import numpy as np
import pytest

from release_me.models import Frame, ReleaseRecord
from release_me.providers.local_faces import (
    LOOK_ALIKE_NOTICE,
    MIN_CLARITY,
    MIN_FACE_SCORE,
    SFACE_COSINE_THRESHOLD,
    LocalFaceProvider,
    cosine_to_score,
    merge_detections,
)

# Each "image" is a tag; the fake backend maps tags to faces with fixed embeddings.
ALICE = np.array([1.0, 0.0, 0.0])
BOB = np.array([0.0, 1.0, 0.0])
ALICE_NOISY = np.array([0.95, 0.2, 0.0])
SCENES = {"a": [ALICE], "b": [BOB], "ab": [ALICE_NOISY, BOB], "none": []}


class FakeImage(str):
    """A path standing in for pixels; slicing (face crop) returns itself."""

    shape = (100, 200, 3)  # height, width, channels — as a decoded cv2 image

    def __getitem__(self, key):  # type: ignore[override]
        return self if isinstance(key, tuple) else str.__getitem__(self, key)


def _tag(image: str) -> str:
    return Path(image).stem.split("_")[0]


class FakeBackend:
    """YuNet row layout: [x, y, w, h, 10 landmark values, score]. The fake
    stores the face's position in the scene in the first landmark slot."""

    def load(self, path: str):
        return FakeImage(path)

    def detect(self, image):
        faces = SCENES[_tag(image)]
        if not faces:
            return np.empty((0, 15))
        return np.array([[10, 10, 20, 20, i, *([0] * 9), 0.95] for i in range(len(faces))])

    def embed(self, image, face):
        return SCENES[_tag(image)][int(face[4])]

    def clarity(self, image, face):
        return 0.6


class FakeCelebrity:
    def __init__(self) -> None:
        self.calls = 0

    def recognise(self, image):
        self.calls += 1
        return ("Famous Person", 0.99) if self.calls == 1 else None


def _frames(*tags: str) -> list[Frame]:
    return [Frame(index=i, timestamp_s=i * 2.0, path=f"{t}_{i}.jpg") for i, t in enumerate(tags)]


def test_cosine_to_score_anchors() -> None:
    assert cosine_to_score(SFACE_COSINE_THRESHOLD) == pytest.approx(0.5)
    assert cosine_to_score(1.0) == pytest.approx(1.0)
    assert cosine_to_score(0.0) == 0.0


def test_clusters_people_across_frames() -> None:
    provider = LocalFaceProvider(FakeBackend())
    people = provider.analyse(_frames("a", "a", "none", "b", "ab"), [])
    assert len(people) == 2  # Alice (incl. noisy view) and Bob
    alice, bob = people
    assert [(r.start_s, r.end_s) for r in alice.appearances] == [(0.0, 2.0), (8.0, 8.0)]
    assert [(r.start_s, r.end_s) for r in bob.appearances] == [(6.0, 8.0)]


def test_reference_similarity_and_celebrity_cap() -> None:
    celeb = FakeCelebrity()
    provider = LocalFaceProvider(FakeBackend(), celebrity=celeb)
    refs = [ReleaseRecord(release_id="R1", full_name="Alice", reference_image="a_ref.jpg")]
    people = provider.analyse(_frames("a", "b"), refs)
    assert people[0].reference_similarity["R1"] > 0.9  # Alice vs her headshot
    assert people[1].reference_similarity["R1"] < 0.5  # Bob vs Alice's headshot
    assert provider.lookup_public_figures(people, limit=1) == 1
    assert celeb.calls == 1 and people[0].public_figure_name == "Famous Person"


def test_opencv_api_surface() -> None:
    cv2 = pytest.importorskip("cv2")
    assert {"create", "detect", "setInputSize"} <= set(dir(cv2.FaceDetectorYN))
    assert {"create", "alignCrop", "feature", "match"} <= set(dir(cv2.FaceRecognizerSF))


def test_boxes_are_normalised_frame_fractions() -> None:
    people = LocalFaceProvider(FakeBackend()).analyse(_frames("a", "b"), [])
    box = people[0].boxes[0]
    # Fake row is x=10, y=10, w=20, h=20 on a 200x100 frame.
    assert (box.t_s, box.x, box.y, box.w, box.h) == (0.0, 0.05, 0.1, 0.1, 0.2)
    assert people[0].max_frame_share == pytest.approx(0.02)


class BlurredFaceBackend(FakeBackend):
    """Same faces, but too unclear to trust for identity."""

    def clarity(self, image, face):
        return MIN_CLARITY - 0.01


def test_a_clear_person_is_reliable_and_blurred_faces_are_not() -> None:
    clear = LocalFaceProvider(FakeBackend()).analyse(_frames("a", "a", "a", "b"), [])
    alice, bob = clear
    assert (alice.sightings, alice.clear_sightings) == (3, 3)
    assert (bob.sightings, bob.clear_sightings) == (1, 1)  # seen once: counted, but not enough to rely on
    blurred = LocalFaceProvider(BlurredFaceBackend()).analyse(_frames("a", "a", "a", "b"), [])
    assert [(p.sightings, p.clear_sightings) for p in blurred] == [(3, 0), (1, 0)]
    assert len(blurred) == 2  # still reported as people, so nobody on screen is dropped


def test_two_people_in_one_frame_are_never_merged() -> None:
    near_twins = {**SCENES, "twins": [ALICE, np.array([0.99, 0.01, 0.0])]}  # cosine ~1.0
    original = dict(SCENES)
    SCENES.update(near_twins)
    try:
        provider = LocalFaceProvider(FakeBackend())
        people = provider.analyse(_frames("twins", "twins", "twins"), [])
    finally:
        SCENES.clear()
        SCENES.update(original)
    assert len(people) == 2 and all(p.sightings == 3 for p in people)
    assert provider.notices == [LOOK_ALIKE_NOTICE]  # and the reviewer is told to check


class BrokenFingerprintBackend(FakeBackend):
    def embed(self, image, face):
        return np.array([np.nan, 0.0, 0.0])


def test_a_face_with_an_unusable_fingerprint_is_skipped_not_fatal() -> None:
    assert LocalFaceProvider(BrokenFingerprintBackend()).analyse(_frames("a", "b"), []) == []


class ZeroFingerprintBackend(FakeBackend):
    def embed(self, image, face):
        return np.zeros(3)


def test_an_all_zero_fingerprint_is_also_skipped() -> None:
    assert LocalFaceProvider(ZeroFingerprintBackend()).analyse(_frames("a"), []) == []


class UnsureBackend(FakeBackend):
    """Every face scores just under what counts as a face."""

    def detect(self, image):
        rows = super().detect(image)
        rows[:, -1] = MIN_FACE_SCORE - 0.01
        return rows


def test_a_possible_face_is_not_reported_but_is_kept_for_covering() -> None:
    provider = LocalFaceProvider(UnsureBackend())
    assert provider.analyse(_frames("a", "none"), []) == []
    assert [(b.t_s, b.x, b.w) for b in provider.unsure_faces] == [(0.0, 0.05, 0.1)]
    LocalFaceProvider.analyse(provider, _frames("none"), [])
    assert provider.unsure_faces == []  # nothing carried over from the last programme


def test_a_face_with_an_unusable_fingerprint_is_still_covered() -> None:
    provider = LocalFaceProvider(BrokenFingerprintBackend())
    provider.analyse(_frames("a"), [])
    assert len(provider.unsure_faces) == 1


def test_a_face_found_at_both_sizes_is_counted_once_and_the_surest_box_is_kept() -> None:
    def row(x: float, score: float) -> list[float]:
        return [x, 10, 100, 100, *([0] * 10), score]

    merged = merge_detections(np.array([row(10, 0.7), row(14, 0.95), row(300, 0.85)]))
    assert [(r[0], r[-1]) for r in merged] == [(14, 0.95), (300, 0.85)]
    assert merge_detections(np.empty((0, 15))).shape == (0, 15)


def test_a_face_that_stays_put_in_a_shot_is_one_person_even_when_it_turns_away() -> None:
    turned = np.array([0.3, 0.0, 0.954])  # cosine 0.3: below the published match, above a cut
    original = dict(SCENES)
    SCENES["turned"] = [turned]
    try:
        class Turning(FakeBackend):
            def clarity(self, image, face):
                return 0.1 if _tag(image) == "turned" else 0.6

        same_shot = LocalFaceProvider(Turning()).analyse(_frames("a", "a", "a", "turned"), [])
        cut = _frames("a", "a", "a", "turned")
        cut[3].timestamp_s = 5.0  # one second after the last frame: a cut
        after_cut = LocalFaceProvider(Turning()).analyse(cut, [])
    finally:
        SCENES.clear()
        SCENES.update(original)
    assert [p.sightings for p in same_shot] == [4]
    assert [p.sightings for p in after_cut] == [3, 1]
