"""Age decisions (age.py) and how they reach the findings (HSE-01, HSE-04)."""

from types import SimpleNamespace

import numpy as np
import pytest

from release_me.age import AGE_GROUPS, crop_face, judge, pick_spread
from release_me.compliance import age_check_flag, is_possible_minor
from release_me.masking import must_mask
from release_me.models import AgeBand, ClearanceStatus, PersonCandidate, ReleaseRecord, Severity, TimeRange
from release_me.pipeline import _person_finding
from release_me.compliance import ProgrammeContext
from release_me.providers.local_faces import LocalFaceProvider
from release_me.review import Category, category_of
from release_me.rules import Thresholds
from release_me.shots import hide_face


def _probs(under_10: float, teens: float, twenties: float, over_30: float, faces: int = 6) -> np.ndarray:
    row = [0.0, under_10, teens, twenties, over_30, 0.0, 0.0, 0.0, 0.0]
    assert sum(row) == pytest.approx(1) and len(row) == len(AGE_GROUPS)
    return np.array([row] * faces)


@pytest.mark.parametrize(("probs", "clear", "band"), [
    (_probs(0.80, 0.13, 0.01, 0.06), 38, AgeBand.UNDER_16),   # a young boy in the test programmes
    (_probs(0.09, 0.50, 0.26, 0.15), 74, AgeBand.UNKNOWN),    # a girl of about ten: a possible minor
    (_probs(0.02, 0.14, 0.45, 0.39), 32, AgeBand.AGE_CHECK),  # a teenage boy the model calls 20-29
    (_probs(0.02, 0.13, 0.54, 0.31), 90, AgeBand.AGE_CHECK),  # a teenage girl the model calls 20-29
    (_probs(0.02, 0.14, 0.26, 0.58), 0, AgeBand.AGE_CHECK),   # blurred schoolboys: no clear face, no verdict
    (_probs(0.01, 0.03, 0.33, 0.63), 276, AgeBand.ADULT),
])
def test_verdicts_on_figures_measured_from_real_programmes(probs: np.ndarray, clear: int, band: AgeBand) -> None:
    assert judge(probs, clear).band is band


def test_a_child_is_never_an_adult_however_the_rest_is_split() -> None:
    for teens in np.arange(0.17, 1.0, 0.05):
        for share in (0.0, 0.5, 1.0):
            rest = 1 - teens
            assert judge(_probs(0, teens, rest * (1 - share), rest * share), 50).band is not AgeBand.ADULT


def test_no_face_to_judge_is_a_check_or_minor_never_an_adult() -> None:
    assert judge(np.empty((0, 9)), 0).band is AgeBand.UNKNOWN


def test_faces_are_spread_over_the_programme() -> None:
    assert pick_spread(list(range(5))) == [0, 1, 2, 3, 4]
    chosen = pick_spread(list(range(100)))
    assert len(chosen) == 12 and chosen[0] == 0 and chosen[-1] == 99


def test_crop_stays_inside_the_picture() -> None:
    crop = crop_face(np.zeros((100, 200, 3), "uint8"), np.array([190, -5, 20, 20, 0.9]))
    assert 0 < crop.shape[0] <= 30 and 0 < crop.shape[1] <= 30


def _person(band: AgeBand, clear: int = 20, share: float = 0.1, seconds: float = 60, **kw) -> PersonCandidate:
    return PersonCandidate(track_id="t", appearances=[TimeRange(start_s=0, end_s=seconds)], age_band=band,
                           clear_sightings=clear, sightings=max(clear, 1), max_frame_share=share, **kw)


def _finding(person: PersonCandidate, releases: list[ReleaseRecord] | None = None):
    return _person_finding(1, person, releases or [], ProgrammeContext(), Thresholds())


def test_age_check_is_one_flag_in_people_and_still_hidden() -> None:
    person = _person(AgeBand.AGE_CHECK, estimated_age_low=10, estimated_age_high=29)
    finding = _finding(person)
    assert [f.rule_id for f in finding.flags] == ["HSE-04"]
    assert "teenager to 29" in finding.flags[0].message
    assert category_of(finding) is Category.PEOPLE
    assert must_mask(person) and not is_possible_minor(person, None)


def test_someone_in_their_twenties_gets_a_note_and_stays_hidden() -> None:
    # Measured: adults in The Apprentice averaged 0.05 to 0.09, and no teenager in seven programmes under 0.18.
    person = _person(AgeBand.AGE_CHECK, estimated_age_low=10, estimated_age_high=29, under_20_chance=0.05)
    finding = _finding(person)
    assert [(f.rule_id, f.severity) for f in finding.flags] == [("HSE-04", Severity.INFO)]
    assert "in their twenties" in finding.flags[0].message
    state = SimpleNamespace(categories={finding.finding_id: Category.PEOPLE})
    assert must_mask(person) and hide_face(finding, state)


@pytest.mark.parametrize(("chance", "clear"), [(0.18, 40), (0.10, 40), (None, 40), (0.05, 2)])
def test_anyone_who_looks_younger_or_was_not_seen_well_is_still_a_warning(chance: float | None, clear: int) -> None:
    person = _person(AgeBand.AGE_CHECK, clear=clear, under_20_chance=chance)
    flag = age_check_flag(person, None)
    assert flag is not None and flag.severity is Severity.WARN


def test_a_release_stating_an_adult_age_answers_the_check() -> None:
    release = ReleaseRecord(release_id="R", full_name="A B", age=24, signed=True)
    assert age_check_flag(_person(AgeBand.AGE_CHECK), release) is None
    assert age_check_flag(_person(AgeBand.AGE_CHECK), ReleaseRecord(release_id="R", full_name="A B")) is not None


def test_a_brief_background_face_needs_a_look_not_a_release() -> None:
    finding = _finding(_person(AgeBand.AGE_CHECK, clear=1, share=0.01, seconds=1))
    assert finding.label.startswith("Background face") and finding.clearance is ClearanceStatus.NEEDS_REVIEW
    large = _finding(_person(AgeBand.AGE_CHECK, clear=1, share=0.2, seconds=1))
    assert large.clearance is ClearanceStatus.UNCLEARED


def test_without_an_age_model_everyone_stays_a_possible_minor() -> None:
    from test_local_faces import FakeBackend, _frames

    people = LocalFaceProvider(FakeBackend()).analyse(_frames("a", "a", "a"), [])
    assert all(p.age_band is AgeBand.UNKNOWN and is_possible_minor(p, None) for p in people)

    class Adult:
        def group_probabilities(self, faces: list[np.ndarray]) -> np.ndarray:
            return _probs(0, 0.03, 0.1, 0.87, len(faces))

    people = LocalFaceProvider(FakeBackend(), age=Adult()).analyse(_frames("a", "a", "a"), [])
    assert people and all(p.estimated_age_high is not None for p in people)
