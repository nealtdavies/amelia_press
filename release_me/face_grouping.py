"""Group face sightings into people.

Every detected face becomes a *sighting*: the frame it is in, its fingerprint (embedding), whether it is
clear enough to trust, how clear it is, and which *run* it belongs to (the same face staying put from one
sampled frame to the next in one shot). The method follows the published work on television programmes:

1. Runs hold one person, and two faces in one frame are two people. These are the "must-link" and
   "cannot-link" facts every video study uses, and neither needs a human to label anything.
2. Clear faces are grouped first, merging the two most alike groups while their average faces are alike
   enough. **How alike is worked out for each programme**, from the people seen together in it: the
   limit is set just above the likeness of the most similar pair known to be different
   (Brown et al., "Face, Body, Voice", ICCVW 2021, section 3.4, who set their voice limit this way).
3. Groups with at least ``min_clear`` clear sightings become people. Everything else joins one of them
   by its run, or because it matches one of the looks (front, side on ...) that person was often seen with.
4. What is left is reported so nobody on screen is dropped, but marked as not reliably identified. Clear
   faces among it are grouped by likeness. Unclear ones are only followed within their shot: blurred faces
   look like each other, so grouping them by likeness puts strangers together.

When in doubt people are kept apart. The recogniser cannot tell some young sisters from each other (two
in a test programme scored 0.77); listing a child twice costs the reviewer one click, but two children
listed as one would hide a child. Averages are weighted by clarity, as in Gong et al., "C-FAN" (2019).
Measurements on the test programmes are in docs/FACES.md.
"""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from dataclasses import dataclass

import numpy as np

# A person needs this many clear sightings to count as reliably identified.
MIN_CLEAR_SIGHTINGS = 3
# An unclear face may only be matched to a person clearly seen in this many separate moments: the average
# of a few near-identical frames is too unreliable to decide who a blurred face is.
MIN_MOMENTS_TO_ATTACH = 4
# Two faces in neighbouring frames of one shot are one run if their boxes overlap this much and their
# fingerprints agree at least this much.
RUN_MIN_OVERLAP = 0.4
RUN_MIN_LIKENESS = 0.25
# The limit for merging two groups is set per programme between these two. The lower is used when few
# people are seen together. The upper stops one very alike pair (sisters) from splitting everyone else.
MERGE_THRESHOLD = 0.50
MAX_MERGE_THRESHOLD = 0.60
MERGE_MARGIN = 0.01  # above the most alike pair known to be different
# An unclear face joins a person if it is this much like one of their looks, a look being an average of at
# least this many faces that are nearly the same.
ATTACH_THRESHOLD = 0.42
MIN_LOOK = 3
LEFTOVER_THRESHOLD = 0.50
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
    clear: bool  # clear enough to trust for identity
    quality: float = 1.0  # how much it counts in its person's average face
    run: int | None = None  # sightings of one face staying put through a shot share a number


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
            sims = _unit_rows(np.array(sums)) @ _unit(vec)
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


def most_alike_pair(vecs: np.ndarray, frames: list[int], seed_threshold: float = SEED_THRESHOLD) -> float:
    """How alike the two most similar *different* people in this programme are (0 if no one shares a frame).

    ``vecs`` are the clear faces. Tight groups that were ever seen in one frame are different people.
    """
    if len(vecs) == 0:
        return 0.0
    groups = [m for m in _seed(vecs, frames, seed_threshold) if len(m) >= MIN_CLEAR_SIGHTINGS]
    if len(groups) < 2:
        return 0.0
    units = _unit_rows(np.array([vecs[m].sum(axis=0) for m in groups]))
    in_frame: dict[int, list[int]] = defaultdict(list)
    for k, m in enumerate(groups):
        for f in {frames[i] for i in m}:
            in_frame[f].append(k)
    together = {(a, b) for ks in in_frame.values() for a in ks for b in ks if a < b}
    return max((float(units[a] @ units[b]) for a, b in together), default=0.0)


def merge_threshold(most_alike: float) -> float:
    """How alike two groups' average faces must be, in this programme, to be one person."""
    return min(MAX_MERGE_THRESHOLD, max(MERGE_THRESHOLD, most_alike + MERGE_MARGIN))


def _looks(vecs: np.ndarray, frames: list[int], members: list[int], seed_threshold: float) -> np.ndarray:
    """One person's average face, and the average of each look they were often seen with (front, side on ...)."""
    tight = [[members[j] for j in m] for m in _seed(vecs[members], [frames[i] for i in members], seed_threshold)]
    return _unit_rows(np.array([vecs[m].sum(axis=0) for m in [members, *(t for t in tight if len(t) >= MIN_LOOK)]]))


def _best_match(vec: np.ndarray, looks: list[np.ndarray], threshold: float) -> int | None:
    """The person with a look most like ``vec``, if it is alike enough."""
    if not looks:
        return None
    sims = [float((person @ vec).max()) for person in looks]
    best = int(np.argmax(sims))
    return best if sims[best] >= threshold else None


def group_sightings(
    sightings: list[Sighting],
    threshold: float,
    *,
    most_alike: float | None = None,
    min_clear: int = MIN_CLEAR_SIGHTINGS,
    seed_threshold: float = SEED_THRESHOLD,
    max_micro: int = MAX_MICRO_GROUPS,
) -> list[Group]:
    """Group ``sightings`` into people; ``threshold`` is the cosine at which one face matches a person.

    ``most_alike`` is :func:`most_alike_pair` for the clear faces, if the caller has already worked it out.
    """
    if not sightings:
        return []
    units = np.array([_unit(s.vec) for s in sightings])
    weighted = units * np.array([[max(s.quality, 1e-3)] for s in sightings])
    frames = [s.frame for s in sightings]
    clear = [i for i, s in enumerate(sightings) if s.clear]

    anchors: list[list[int]] = []
    pool = [i for i, s in enumerate(sightings) if not s.clear]
    if clear:
        clear_frames = [frames[i] for i in clear]
        if most_alike is None:
            most_alike = most_alike_pair(weighted[clear], clear_frames, seed_threshold)
        limit = max(threshold, merge_threshold(most_alike))
        for members in _merge(weighted[clear], clear_frames, limit, seed_threshold, max_micro):
            original = [clear[j] for j in members]
            if len(original) >= min_clear:
                anchors.append(original)
            else:
                pool.extend(original)

    looks = [_looks(weighted, frames, m, seed_threshold) for m in anchors]
    anchor_frames = [set(frames[i] for i in m) for m in anchors]
    moments = [len({("face", i) if (run := sightings[i].run) is None else ("run", run) for i in m})
               for m in anchors]  # fixed: unclear faces add nothing
    run_votes: dict[int, Counter[int]] = defaultdict(Counter)
    for k, m in enumerate(anchors):
        for i in m:
            if (run := sightings[i].run) is not None:
                run_votes[run][k] += 1

    parcels: dict[tuple[str, int], list[int]] = defaultdict(list)  # a run's unclear faces are placed together
    for i in sorted(pool):
        run = sightings[i].run
        parcels[("face", i) if run is None else ("run", run)].append(i)
    leftover: list[int] = []
    for (kind, number), members in parcels.items():
        clash = [any(frames[i] in seen for i in members) for seen in anchor_frames]
        votes = run_votes[number].most_common(1) if kind == "run" and number in run_votes else []
        home = votes[0][0] if votes and not clash[votes[0][0]] else None
        if home is None:
            home = _best_match(_unit(weighted[members].sum(axis=0)), looks, max(threshold, ATTACH_THRESHOLD))
            if home is not None and (clash[home] or moments[home] < MIN_MOMENTS_TO_ATTACH):
                home = None
        if home is None:
            leftover.extend(members)
        else:
            anchors[home].extend(members)
            anchor_frames[home].update(frames[i] for i in members)

    groups = [Group(tuple(sorted(m)), sum(sightings[i].clear for i in m)) for m in anchors]
    return groups + _brief_groups(sightings, weighted, leftover, max(threshold, LEFTOVER_THRESHOLD),
                                  seed_threshold, max_micro)


def _brief_groups(sightings: list[Sighting], vecs: np.ndarray, leftover: list[int], threshold: float,
                  seed_threshold: float, max_micro: int) -> list[Group]:
    """Faces that belong to no reliable person: clear ones grouped by likeness, unclear ones by run only."""
    clear = [i for i in leftover if sightings[i].clear]
    briefs: list[list[int]] = []
    if clear:
        briefs = [[clear[j] for j in members] for members in _merge(
            vecs[clear], [sightings[i].frame for i in clear], threshold, seed_threshold, max_micro)]
    of_run = {sightings[i].run: k for k, members in enumerate(briefs) for i in members if sightings[i].run is not None}
    for i in leftover:
        s = sightings[i]
        if s.clear:
            continue
        k = of_run.get(s.run) if s.run is not None else None
        if k is None or any(sightings[j].frame == s.frame for j in briefs[k]):
            briefs.append([])
            k = len(briefs) - 1
            if s.run is not None:
                of_run[s.run] = k
        briefs[k].append(i)
    return [Group(tuple(sorted(m)), sum(sightings[i].clear for i in m)) for m in briefs]


def link_runs(boxes: list[tuple[float, float, float, float]], units: np.ndarray, frames: list[int],
              same_shot_as_previous: set[int]) -> list[int]:
    """Number the runs: a face that stays put into the next sampled frame of the same shot is one person.

    ``boxes`` are ``x, y, w, h``; ``same_shot_as_previous`` holds the frames with no cut since the one
    before. The fingerprint must also agree a little, in case a cut was not detected.
    """
    by_frame: dict[int, list[int]] = defaultdict(list)
    for i, f in enumerate(frames):
        by_frame[f].append(i)
    run = list(range(len(boxes)))
    for f in sorted(by_frame):
        if f not in same_shot_as_previous:
            continue
        links = sorted(((overlap(boxes[a], boxes[b]), a, b) for a in by_frame.get(f - 1, []) for b in by_frame[f]
                        if float(units[a] @ units[b]) >= RUN_MIN_LIKENESS), reverse=True)
        used: set[int] = set()
        for shared, a, b in links:
            if shared < RUN_MIN_OVERLAP or a in used or b in used:
                continue
            used |= {a, b}
            run[b] = run[a]
    return run


def overlap(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    """Shared area of two ``x, y, w, h`` boxes as a part of the area they cover together."""
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    return w * h / (a[2] * a[3] + b[2] * b[3] - w * h)
