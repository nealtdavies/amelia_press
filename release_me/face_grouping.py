"""Group face sightings into people.

Every detected face becomes a *sighting* (the frame it is in, its embedding, and whether it is
clear enough to trust). Sightings are grouped into people in three steps:

1. Clear sightings only are grouped, merging the two most alike groups while their average faces are at
   least ``MERGE_THRESHOLD`` alike, with one hard rule: two
   sightings in the same frame are different people, so groups that were ever seen together in a
   frame are never merged.
2. Groups with at least ``min_clear`` clear sightings become people. Every other sighting (weak
   ones, and members of smaller groups) joins one of them only if it clearly matches
   (cosine >= ``threshold``), is not in a frame where that person already appears, and that person
   already has at least ``MIN_CLEAR_TO_ATTACH`` clear sightings.
3. What is left is grouped among itself by the same rules. These are brief appearances, reported as
   people so nobody on screen is dropped, but marked as not reliably identified.

Why not one pass against the nearest running average (the earlier method)? On a real 44-minute
programme it split seven people into eighteen: blurred, tiny or side-on faces failed to match and each
started a new "person". The grouping here gave seven, checked by eye by someone who knows the show.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass

import numpy as np

# A face narrower than this fraction of the frame is too small to trust for identity. About 50 px on
# a 1280 px frame. Chosen on one programme; to be validated on more (docs/FACES.md).
MIN_CLEAR_WIDTH = 0.04
# A person needs this many clear sightings to count as reliably identified.
MIN_CLEAR_SIGHTINGS = 3
# A weak (unclear) face may only join a person who already has this many clear sightings: the average
# of two or three faces is too unreliable to decide who a blurred face is. On the test programme the
# only wrong match came from attaching a weak face to a person with three clear sightings.
MIN_CLEAR_TO_ATTACH = 5
# Two groups of clear faces are one person only if their average faces are at least this alike. It is
# stricter than the published single-pair threshold (0.363) because averages of many faces look more
# alike than the faces themselves. At 0.363 a young boy was merged into an adult woman in one test
# programme (37 faces, average pair similarity 0.21) and a woman into a man in another. Both separate at
# 0.40, and the main people in all four test programmes stay whole up to 0.44.
MERGE_THRESHOLD = 0.42
# The merge step compares every pair of micro-groups, so it needs memory in proportion to their square.
# Above this many, the seeding is loosened a little (never below MIN_SEED_THRESHOLD), and if that is
# not enough the groups are returned unmerged rather than risk running out of memory.
MAX_MICRO_GROUPS = 4000
MIN_SEED_THRESHOLD = 0.45
# Stage one: sightings this similar are the same person without question. Only to keep the merging
# fast on long programmes; it does not change which people come out.
SEED_THRESHOLD = 0.6


log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Sighting:
    frame: int  # frame index; two sightings in one frame are two different people
    vec: np.ndarray  # unit-length embedding
    clear: bool  # large and confident enough to trust for identity


@dataclass(frozen=True)
class Group:
    members: tuple[int, ...]  # indices into the sightings given
    clear_members: int  # how many of them were clear


def _unit(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n else v


def _unit_rows(m: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    return m / np.where(norms == 0, 1.0, norms)


def _seed(vecs: np.ndarray, frames: list[int], seed_threshold: float) -> list[list[int]]:
    """Cheap first pass: tight micro-groups, never putting two sightings of one frame together."""
    sums: list[np.ndarray] = []
    seen: list[set[int]] = []
    members: list[list[int]] = []
    for i, vec in enumerate(vecs):
        target = None
        if sums:
            sims = _unit_rows(np.array(sums)) @ vec
            for k in np.argsort(-sims):
                if sims[k] < seed_threshold:
                    break
                if frames[i] not in seen[k]:
                    target = int(k)
                    break
        if target is None:
            sums.append(vec.copy())
            seen.append({frames[i]})
            members.append([i])
        else:
            sums[target] = sums[target] + vec
            seen[target].add(frames[i])
            members[target].append(i)
    return members


def _merge(vecs: np.ndarray, frames: list[int], threshold: float, seed_threshold: float,
           max_micro: int = MAX_MICRO_GROUPS) -> list[list[int]]:
    """Merge ``vecs`` by the likeness of group averages (indices returned), honouring the same-frame rule."""
    if len(vecs) == 0:
        return []
    micro = _seed(vecs, frames, seed_threshold)
    while len(micro) > max_micro and seed_threshold > MIN_SEED_THRESHOLD:
        seed_threshold = max(MIN_SEED_THRESHOLD, seed_threshold - 0.05)
        micro = _seed(vecs, frames, seed_threshold)
    if len(micro) > max_micro:
        log.warning("face grouping: %d distinct face groups is more than can be merged (limit %d); "
                    "returning them unmerged", len(micro), max_micro)
        return micro
    n = len(micro)
    sums = np.array([vecs[m].sum(axis=0) for m in micro])
    in_frame: dict[int, list[int]] = defaultdict(list)
    for k, m in enumerate(micro):
        for f in {frames[i] for i in m}:
            in_frame[f].append(k)
    conflict = np.zeros((n, n), dtype=bool)
    for ks in in_frame.values():
        if len(ks) > 1:
            conflict[np.ix_(ks, ks)] = True
    np.fill_diagonal(conflict, True)
    alive = np.ones(n, dtype=bool)
    units = _unit_rows(sums)
    sim = units @ units.T
    while True:
        masked = np.where(conflict | ~alive[:, None] | ~alive[None, :], -9.0, sim)
        a, b = np.unravel_index(int(np.argmax(masked)), masked.shape)
        if masked[a, b] < threshold:
            break
        micro[a] += micro[b]
        micro[b] = []
        sums[a] += sums[b]
        alive[b] = False
        conflict[a] |= conflict[b]
        conflict[:, a] = conflict[a]
        conflict[a, a] = True
        row = _unit_rows(sums[a:a + 1]) @ _unit_rows(sums).T
        sim[a, :] = row[0]
        sim[:, a] = row[0]
    return [micro[k] for k in np.flatnonzero(alive)]


def group_sightings(
    sightings: list[Sighting],
    threshold: float,
    *,
    min_clear: int = MIN_CLEAR_SIGHTINGS,
    seed_threshold: float = SEED_THRESHOLD,
    max_micro: int = MAX_MICRO_GROUPS,
) -> list[Group]:
    """Group ``sightings`` into people; ``threshold`` is the cosine at which two faces are one person."""
    if not sightings:
        return []
    vecs = np.array([_unit(s.vec) for s in sightings])
    frames = [s.frame for s in sightings]
    clear = [i for i, s in enumerate(sightings) if s.clear]

    anchors: list[list[int]] = []
    pool = [i for i, s in enumerate(sightings) if not s.clear]
    for members in (_merge(vecs[clear], [frames[i] for i in clear], max(threshold, MERGE_THRESHOLD),
                           seed_threshold, max_micro) if clear else []):
        original = [clear[j] for j in members]
        if len(original) >= min_clear:
            anchors.append(original)
        else:
            pool.extend(original)

    anchor_vec = [_unit(vecs[m].sum(axis=0)) for m in anchors]
    anchor_frames = [set(frames[i] for i in m) for m in anchors]
    clear_count = [sum(sightings[i].clear for i in m) for m in anchors]  # fixed: weak faces add nothing
    leftover: list[int] = []
    for i in sorted(pool):
        best, best_sim = None, threshold
        for k, centroid in enumerate(anchor_vec):
            if frames[i] in anchor_frames[k] or clear_count[k] < MIN_CLEAR_TO_ATTACH:
                continue
            s = float(vecs[i] @ centroid)
            if s >= best_sim:
                best, best_sim = k, s
        if best is None:
            leftover.append(i)
        else:
            anchors[best].append(i)
            anchor_frames[best].add(frames[i])

    groups = [Group(tuple(sorted(m)), sum(sightings[i].clear for i in m)) for m in anchors]
    if leftover:
        for members in _merge(vecs[leftover], [frames[i] for i in leftover], threshold, seed_threshold, max_micro):
            original = [leftover[j] for j in members]
            groups.append(Group(tuple(sorted(original)), sum(sightings[i].clear for i in original)))
    return groups
