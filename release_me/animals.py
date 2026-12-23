"""Take pets, livestock and animal ornaments off the list of people who need a release.

The face detector sometimes accepts a dog's face, and a dog seen clearly five times became a person in one
programme. The picture model already used for badges (OWLv2, on our own server) finds things from a description,
so it is asked what is at the exact place of the face. What is beside the face does not count: a woman holding a
cat was called a cat until the question was limited to that place.

Losing a real person would be far worse than listing a dog, so:

* only someone unnamed whom the age model could not place is asked about, and never anyone listed as a child;
* every picture examined must be much more like an animal than like any person, and one of them plainly so;
* each removal is written in the report with the time, and the face stays covered in everything sent out.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

import numpy as np

from .corroboration import clock
from .face_grouping import MIN_CLEAR_SIGHTINGS
from .models import AgeBand, Box, Frame, PersonCandidate

# As the model's own tokenizer encodes them. Fixed, so the tokenizer is not needed at run time.
PERSON_QUERIES: tuple[tuple[int, ...], ...] = (
    (49406, 320, 2751, 1710, 49407),  # a human face
    (49406, 320, 2533, 568, 1375, 49407),  # a person's head
    (49406, 320, 786, 49407),  # a man
    (49406, 320, 2308, 49407),  # a woman
    (49406, 320, 2913, 49407),  # a child
)
ANIMAL_QUERIES: tuple[tuple[int, ...], ...] = (
    (49406, 320, 1929, 49407),  # a dog
    (49406, 320, 2368, 49407),  # a cat
    (49406, 320, 4558, 49407),  # a horse
    (49406, 320, 9706, 49407),  # a cow
    (49406, 320, 9629, 49407),  # a sheep
    (49406, 320, 3329, 49407),  # a bird
    (49406, 550, 4668, 49407),  # an animal
)
LOOKS = 4  # one sheet of the model's input
MIN_LOOKS = 2
MIN_ANIMAL_SCORE = 0.30  # in at least one picture
FACE_OVERLAP = 0.3  # the model outlines the whole dog, which is bigger than its face: at 0.4 it was missed
TIMES_MORE_ANIMAL = 2.0  # animals scored 2.8 or more in every picture, and no real person above 0.63 in all of theirs
MARGIN_FACES = 0.35  # of the longer side of the face, kept around it


class PlaceBackend(Protocol):
    def scores_at(self, pictures: list[np.ndarray], places: list[tuple[float, float, float, float]],
                  queries: tuple[tuple[int, ...], ...], overlap: float) -> list[np.ndarray | None]:
        """For each BGR picture, the best score of each description at its (x, y, w, h), or None if nothing is there."""


def _close_up(path: str, face: Box) -> tuple[np.ndarray, tuple[float, float, float, float]] | None:
    import cv2

    picture = cv2.imread(path)
    if picture is None:
        return None
    height, width = picture.shape[:2]
    x, y, w, h = face.x * width, face.y * height, face.w * width, face.h * height
    margin = MARGIN_FACES * max(w, h)
    left, top = int(max(0, x - margin)), int(max(0, y - margin))
    crop = picture[top:int(y + h + margin), left:int(x + w + margin)]
    return (crop, (x - left, y - top, w, h)) if crop.size else None


class AnimalCheck:
    def __init__(self, backend: PlaceBackend) -> None:
        self._backend = backend

    def is_animal(self, person: PersonCandidate, paths: dict[float, str]) -> bool:
        if (person.age_band is not AgeBand.AGE_CHECK or person.clear_sightings < MIN_CLEAR_SIGHTINGS
                or person.on_screen_name or person.spoken_name):
            return False
        largest = sorted(person.boxes, key=lambda b: -b.w * b.h)[:LOOKS]
        looks = [look for b in largest if (path := paths.get(round(b.t_s, 3))) and (look := _close_up(path, b))]
        if len(looks) < MIN_LOOKS:
            return False
        answers = self._backend.scores_at([p for p, _ in looks], [b for _, b in looks],
                                          PERSON_QUERIES + ANIMAL_QUERIES, FACE_OVERLAP)
        best = [(scores[:len(PERSON_QUERIES)].max(), scores[len(PERSON_QUERIES):].max())
                for scores in answers if scores is not None]
        return (len(best) == len(looks)
                and all(animal >= TIMES_MORE_ANIMAL * person for person, animal in best)
                and max(animal for _, animal in best) >= MIN_ANIMAL_SCORE)

    def split(self, frames: Sequence[Frame],
              people: Sequence[PersonCandidate]) -> tuple[list[PersonCandidate], list[str]]:
        """(the people to report, a notice naming the time of each animal left out)."""
        paths = {round(f.timestamp_s, 3): f.path for f in frames}
        animals = [p for p in people if self.is_animal(p, paths)]
        if not animals:
            return list(people), []
        times = ", ".join(clock(p.appearances[0].start_s) for p in animals)
        return [p for p in people if not any(p is a for a in animals)], [
            f"{len(animals)} face(s) taken to be an animal or an ornament of one and not listed as a person, "
            f"first seen at {times}."]
