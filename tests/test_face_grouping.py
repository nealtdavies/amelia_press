"""Grouping face sightings into people (synthetic embeddings: no real person's face data in the repo)."""

import numpy as np

import pytest

from release_me.face_grouping import (ATTACH_THRESHOLD, MAX_MERGE_THRESHOLD, MERGE_THRESHOLD, MIN_CLEAR_SIGHTINGS,
                                      MIN_MOMENTS_TO_ATTACH, Sighting, group_sightings, link_runs, merge_threshold,
                                      most_alike_pair)

THRESHOLD = 0.363  # the published SFace same-person cosine
DIM = 16


def _axis(i: int) -> np.ndarray:
    v = np.zeros(DIM)
    v[i] = 1.0
    return v


def _unit(v: np.ndarray) -> np.ndarray:
    return v / np.linalg.norm(v)


def _near(base: np.ndarray, rng: np.random.Generator, noise: float = 0.15) -> np.ndarray:
    return _unit(base + noise * rng.standard_normal(DIM))


def _sightings(base: np.ndarray, frames: range, clear: bool = True, seed: int = 0) -> list[Sighting]:
    rng = np.random.default_rng(seed)
    return [Sighting(f, _near(base, rng), clear) for f in frames]


def _sizes(groups) -> list[int]:
    return sorted((len(g.members) for g in groups), reverse=True)


def test_nothing_in_nothing_out() -> None:
    assert group_sightings([], THRESHOLD) == []


def test_one_person_seen_in_many_frames_is_one_group() -> None:
    groups = group_sightings(_sightings(_axis(0), range(40)), THRESHOLD)
    assert len(groups) == 1 and groups[0].clear_members == 40


def test_different_people_stay_apart() -> None:
    s = _sightings(_axis(0), range(0, 20), seed=1) + _sightings(_axis(1), range(20, 40), seed=2)
    assert _sizes(group_sightings(s, THRESHOLD)) == [20, 20]


def test_two_faces_in_one_frame_are_never_the_same_person_even_if_they_look_alike() -> None:
    rng = np.random.default_rng(3)
    twin_a, twin_b = _unit(_axis(0) + 0.05 * _axis(1)), _unit(_axis(0) - 0.05 * _axis(1))  # cosine ~0.995
    s = [x for f in range(6) for x in (Sighting(f, _near(twin_a, rng, 0.01), True),
                                       Sighting(f, _near(twin_b, rng, 0.01), True))]
    assert _sizes(group_sightings(s, THRESHOLD)) == [6, 6]


def test_a_side_on_face_still_joins_its_person_but_only_where_that_person_is_absent() -> None:
    frontal = _sightings(_axis(0), range(0, 10))
    profile_vec = _unit(0.5 * _axis(0) + 0.87 * _axis(5))  # cosine 0.5 to the frontal views
    profile_elsewhere = Sighting(50, profile_vec, False)
    profile_same_frame = Sighting(3, profile_vec, False)  # frame 3 already shows this person
    groups = group_sightings(frontal + [profile_elsewhere, profile_same_frame], THRESHOLD)
    sizes = _sizes(groups)
    assert sizes == [11, 1]  # joined once; the one in an already-occupied frame is someone else
    assert sorted(g.clear_members for g in groups) == [0, 10]


def test_a_weak_face_that_matches_nobody_is_kept_as_its_own_brief_appearance() -> None:
    s = _sightings(_axis(0), range(10)) + [Sighting(99, _axis(7), False)]
    groups = group_sightings(s, THRESHOLD)
    assert _sizes(groups) == [10, 1]
    brief = next(g for g in groups if len(g.members) == 1)
    assert brief.clear_members == 0 < MIN_CLEAR_SIGHTINGS


def test_blurry_faces_alone_never_make_a_reliable_person() -> None:
    # They look alike because they are blurred, so likeness joins none of them; only a shared run does.
    apart = _sightings(_axis(2), range(30), clear=False)
    assert _sizes(group_sightings(apart, THRESHOLD)) == [1] * 30
    one_shot = [Sighting(s.frame, s.vec, False, run=7) for s in apart[:5]]
    [group] = group_sightings(one_shot, THRESHOLD)
    assert len(group.members) == 5 and group.clear_members == 0


def test_an_unclear_face_follows_a_brief_clear_one_in_its_shot() -> None:
    s = [Sighting(0, _axis(0), True, run=1), Sighting(1, _axis(4), False, run=1), Sighting(9, _axis(4), False, run=2)]
    assert _sizes(group_sightings(s, THRESHOLD)) == [2, 1]


def test_too_few_clear_sightings_means_a_brief_appearance_not_a_person() -> None:
    s = _sightings(_axis(0), range(10)) + _sightings(_axis(3), range(20, 22), seed=4)
    groups = group_sightings(s, THRESHOLD)
    assert _sizes(groups) == [10, 2]
    assert sorted(g.clear_members for g in groups) == [2, 10]  # 2 < MIN_CLEAR_SIGHTINGS


def test_a_loose_match_below_the_threshold_does_not_attach() -> None:
    s = _sightings(_axis(0), range(10))
    s.append(Sighting(77, _unit(0.38 * _axis(0) + 0.92 * _axis(8)), False))  # cosine 0.38
    assert 0.38 < ATTACH_THRESHOLD
    assert _sizes(group_sightings(s, THRESHOLD)) == [10, 1]


def test_every_sighting_ends_up_in_exactly_one_group() -> None:
    rng = np.random.default_rng(5)
    s = []
    for f in range(60):
        for who in rng.choice(6, size=rng.integers(1, 4), replace=False):
            s.append(Sighting(f, _near(_axis(int(who)), rng, 0.3), bool(rng.random() > 0.3)))
    groups = group_sightings(s, THRESHOLD)
    members = sorted(m for g in groups for m in g.members)
    assert members == list(range(len(s)))
    for g in groups:
        frames = [s[m].frame for m in g.members]
        assert len(frames) == len(set(frames)), "one person twice in a frame"


def test_a_long_programme_is_grouped_quickly_and_correctly() -> None:
    rng = np.random.default_rng(6)
    ids = [who for _ in range(900) for who in range(4)]
    s = [Sighting(f, _near(_axis(who), rng, 0.15), True) for f in range(900) for who in range(4)]  # 3,600 faces
    groups = group_sightings(s, THRESHOLD)
    assert _sizes(groups) == [900] * 4
    assert all(len({ids[m] for m in g.members}) == 1 for g in groups)  # and nobody is mixed up


def test_a_weak_face_is_not_attached_to_a_person_seen_clearly_only_a_few_times() -> None:
    few = MIN_MOMENTS_TO_ATTACH - 1  # a perfectly good match, but the person's average is too thin to trust
    s = _sightings(_axis(0), range(few)) + [Sighting(90, _axis(0), False)]
    groups = group_sightings(s, THRESHOLD)
    assert _sizes(groups) == [few, 1]
    enough = MIN_MOMENTS_TO_ATTACH
    s = _sightings(_axis(0), range(enough)) + [Sighting(90, _axis(0), False)]
    assert _sizes(group_sightings(s, THRESHOLD)) == [enough + 1]


def test_too_many_distinct_faces_degrade_gracefully_instead_of_exhausting_memory() -> None:
    rng = np.random.default_rng(7)
    s = [Sighting(f, _unit(rng.standard_normal(64)), True) for f in range(40)]  # 40 unrelated faces
    groups = group_sightings(s, THRESHOLD, max_micro=10)
    assert sorted(m for g in groups for m in g.members) == list(range(40))  # nobody lost
    assert all(len(g.members) >= 1 for g in groups)


def _pair(likeness: float) -> tuple[np.ndarray, np.ndarray]:
    return _axis(0), _unit(likeness * _axis(0) + np.sqrt(1 - likeness**2) * _axis(1))


@pytest.mark.parametrize(("most_alike", "expected"), [
    (0.0, MERGE_THRESHOLD), (0.3, MERGE_THRESHOLD), (0.55, 0.56), (0.8, MAX_MERGE_THRESHOLD)])
def test_the_merge_limit_follows_the_programme_within_bounds(most_alike: float, expected: float) -> None:
    assert merge_threshold(most_alike) == pytest.approx(expected)


def test_people_seen_together_set_how_alike_two_groups_must_be() -> None:
    a, b = _pair(0.55)
    together = [Sighting(f, v, True) for f in range(3) for v in (a, b)]
    vecs, frames = np.array([s.vec for s in together]), [s.frame for s in together]
    assert most_alike_pair(vecs, frames) == pytest.approx(0.55)
    # The same two people, now also seen apart: 0.55 alike is no longer enough to join them.
    apart = [Sighting(f, a, True) for f in range(10, 13)] + [Sighting(f, b, True) for f in range(20, 23)]
    assert _sizes(group_sightings(together + apart, THRESHOLD)) == [6, 6]
    # Without anyone seen together there is nothing to learn from, and the default joins them.
    assert most_alike_pair(np.array([s.vec for s in apart]), [s.frame for s in apart]) == 0.0
    assert _sizes(group_sightings(apart, THRESHOLD)) == [6]


def test_nobody_seen_at_all_gives_the_default() -> None:
    assert most_alike_pair(np.empty((0, DIM)), []) == 0.0


def test_an_unclear_face_follows_its_run() -> None:
    clear = [Sighting(f, _axis(0), True, run=1) for f in range(3)]
    turned = Sighting(3, _axis(9), False, run=1)  # nothing like the person, but it is the same face in the shot
    assert _sizes(group_sightings([*clear, turned], THRESHOLD)) == [4]


def test_near_identical_frames_of_one_shot_count_as_one_moment() -> None:
    one_shot = [Sighting(f, _axis(0), True, run=1) for f in range(10)]
    look_alike = Sighting(50, _axis(0), False)
    assert _sizes(group_sightings([*one_shot, look_alike], THRESHOLD)) == [10, 1]


def test_an_unclear_face_can_match_one_look_of_a_person() -> None:
    front, side = _pair(0.55)  # joined as one person, but the average is mostly the front view
    other = _axis(5)
    person = [Sighting(f, front, True) for f in range(40)] + [Sighting(f, side, True) for f in range(40, 44)]
    unclear = _unit(0.45 * side + 0.05 * front + 0.9 * other)
    assert float(unclear @ side) >= ATTACH_THRESHOLD > float(unclear @ front)
    assert _sizes(group_sightings([*person, Sighting(90, unclear, False)], THRESHOLD)) == [45]


def test_runs_follow_a_face_only_while_it_stays_put_in_one_shot() -> None:
    here, there = (0.1, 0.1, 0.2, 0.3), (0.7, 0.1, 0.2, 0.3)
    units = np.array([_axis(0)] * 4)
    assert link_runs([here] * 4, units, [0, 1, 2, 3], {1, 3}) == [0, 0, 2, 2]  # a cut before frame 2
    assert link_runs([here, there], units[:2], [0, 1], {1}) == [0, 1]  # somewhere else in the picture
    assert link_runs([here, here], np.array([_axis(0), _axis(1)]), [0, 1], {1}) == [0, 1]  # a different face
    assert link_runs([here, there, there, here], units, [0, 0, 1, 1], {1}) == [0, 1, 1, 0]
