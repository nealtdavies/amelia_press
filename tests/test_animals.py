"""A pet is not a person who needs a release (animals.py), and no real person is ever lost to that check."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from release_me.animals import ANIMAL_QUERIES, PERSON_QUERIES, AnimalCheck
from release_me.models import AgeBand, Box, Frame, PersonCandidate, TimeRange
from release_me.summary import split_notices

DOG = (0.04, 0.68)  # best score as a person and as an animal: a West Highland terrier in a programme


class FakeModel:
    def __init__(self, *answers: tuple[float, float] | None) -> None:
        self.answers, self.asked = answers, 0

    def scores_at(self, pictures, places, queries, overlap):
        assert queries == PERSON_QUERIES + ANIMAL_QUERIES and overlap == 0.3  # the setting tried on real people
        self.asked += 1
        for picture, (x, y, w, h) in zip(pictures, places, strict=True):
            assert 0 <= x and 0 <= y and x + w <= picture.shape[1] and y + h <= picture.shape[0]
        return [None if a is None else np.array([a[0]] * len(PERSON_QUERIES) + [a[1]] * len(ANIMAL_QUERIES))
                for a in self.answers[:len(pictures)]]


@pytest.fixture
def frames(tmp_path: Path) -> list[Frame]:
    Image.new("RGB", (320, 180), "grey").save(tmp_path / "f.jpg")
    return [Frame(index=i, timestamp_s=2.0 * i, path=str(tmp_path / "f.jpg")) for i in range(4)]


def _someone(band: AgeBand = AgeBand.AGE_CHECK, looks: int = 4, clear: int = 5, **kw: str) -> PersonCandidate:
    return PersonCandidate(track_id="t", appearances=[TimeRange(start_s=1025, end_s=1030)], age_band=band,
                           clear_sightings=clear, sightings=clear,
                           boxes=[Box(t_s=2.0 * i, x=0.4, y=0.3, w=0.1, h=0.2) for i in range(looks)], **kw)


def test_a_dog_is_left_out_and_the_report_says_so(frames: list[Frame]) -> None:
    dog, person = _someone(), _someone(AgeBand.ADULT)
    people, notices = AnimalCheck(FakeModel(DOG, DOG, DOG, DOG)).split(frames, [dog, person])
    assert people == [person]
    assert notices == ["1 face(s) taken to be an animal or an ornament of one and not listed as a person, "
                       "first seen at 17:05."]
    assert split_notices(notices)[0] == notices  # shown, not folded away


def test_an_ornament_needs_only_one_plain_picture(frames: list[Frame]) -> None:
    cat = _someone(looks=3)  # scores of a gold lucky cat in a programme
    assert AnimalCheck(FakeModel((0.0645, 0.183), (0.0833, 0.2773), (0.0545, 0.5367))).split(frames, [cat])[0] == []


@pytest.mark.parametrize("answers", [
    (DOG, DOG, DOG, (0.35, 0.55)), (DOG, DOG, DOG, None), ((0.04, 0.2),) * 4, ((0.4, 0.5),) * 4])
def test_one_doubtful_picture_is_enough_to_keep_someone(frames: list[Frame], answers) -> None:
    someone = _someone()
    assert AnimalCheck(FakeModel(*answers)).split(frames, [someone]) == ([someone], [])


@pytest.mark.parametrize("someone", [
    _someone(AgeBand.UNDER_16), _someone(AgeBand.UNKNOWN), _someone(AgeBand.ADULT), _someone(clear=1),
    _someone(on_screen_name="Jo Bloggs"), _someone(looks=1)])
def test_children_adults_named_people_and_glimpses_are_never_removed(
        frames: list[Frame], someone: PersonCandidate) -> None:
    model = FakeModel(DOG, DOG, DOG, DOG)
    assert AnimalCheck(model).split(frames, [someone]) == ([someone], []) and model.asked == 0
