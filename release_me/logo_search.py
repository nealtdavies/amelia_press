"""Finds a brand's logo again in camera shots where the logo service did not report it (BRD-06, HSE-05).

The service misses logos that are plainly there: small, crowded or half-hidden ones, and now and then a large one.
Where it has found a brand's logo, that piece of picture is an example to look for, and a camera shot holding the
same shape is a sighting too. This runs on our own server: nothing is sent anywhere and there is no charge.

Method: SIFT features, Lowe's ratio test and a RANSAC homography, as in OpenCV's "Feature Matching + Homography
to find Objects" tutorial (ratio 0.7, at least 10 matches). Sources and measurements: docs/BRANDS.md.

An example can turn out to be a graphic the programme laid over the picture, which the logo service reads too.
A graphic stays in one spot on the screen while the picture under it changes, and such an example is not used.

It cannot find a logo the service never found, or one too small or blurred to have any detail.
"""

from __future__ import annotations

import logging
import os
from bisect import bisect_right
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from .camera_shots import shot_starts, shots_at
from .keyframes import appearance_ranges, evenly_sample
from .merging import union_ranges
from .models import Box, DetectedItem, Evidence, Frame

log = logging.getLogger(__name__)

MATCH_RATIO = 0.7          # a match must be this much nearer than the next best one (OpenCV tutorial)
MIN_MATCHES = 10           # matches that must agree on one outline (the tutorial's MIN_MATCH_COUNT)
REPROJECTION_PX = 4.0      # RANSAC tolerance; OpenCV documents 1 to 10
MIN_EXAMPLE_POINTS = 20    # an example with less detail than this cannot be told from anything else
MIN_SIDE_PX = 12           # an outline thinner than this is not a logo anyone could see
SHAPE_TOLERANCE = 2.0      # how far an outline's proportions may differ from the example's (viewing angle)
MAX_EXAMPLES = 40          # per brand, spread over sizes; in testing, every extra example found more
MAX_EXAMPLES_ALL = 160     # shared between the brands, so that many brands do not multiply the time a scan takes
MIN_EXAMPLES = 8           # a brand can still use this many, however many brands there are
FRAMES_PER_SHOT = 2        # two found 83 of the 85 shots that searching every sampled frame found
SAME_SPOT = 0.006          # of the picture's width or height: filmed logos did not repeat this closely
OVERLAY_PICTURES = 3       # different pictures with a match in one spot, to call the example a graphic
DIFFERENT_PICTURE = 40.0   # mean grey-level change between thumbnails; a repeated camera setup stayed under 35
THUMBNAIL = (32, 18)


@dataclass(frozen=True)
class _Example:
    brand: int             # index into the brands being searched for
    width: int
    height: int
    points: Any            # keypoint positions, N x 2
    descriptors: Any       # N x 128


@dataclass(frozen=True)
class _Hit:
    example: int
    position: int          # index into the frames
    box: Box
    matches: int
    picture: Any           # thumbnail of the whole frame


class LogoSearch:
    """The second pass for named logos. Stateless, so one instance serves every scan."""

    def __init__(self, workers: int | None = None) -> None:
        self.workers = workers or len(os.sched_getaffinity(0))  # every core this program is allowed to use

    def analyse(self, brands: Sequence[DetectedItem], frames: list[Frame]) -> int:
        """Adds to each brand the sightings found in other camera shots. Returns how many shots were added."""
        if not brands or not frames:
            return 0
        examples = self._examples(brands, frames)
        if not examples:
            return 0
        starts = shot_starts(frames)
        counted = [shots_at([*(a.start_s for a in b.appearances), *(x.t_s for x in b.boxes)], starts) for b in brands]
        wanted = self._frames_to_search(frames, starts, counted, {e.brand for e in examples})
        log.info("logo search: %d example(s), %d frame(s) to search", len(examples), len(wanted))
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            hits = [hit for found in pool.map(
                lambda job: self._search(frames, job[0], job[1], examples), wanted) for hit in found]
        overlays = _overlays(hits)
        added = 0
        for index, brand in enumerate(brands):
            mine = [h for h in hits if examples[h.example].brand == index and h.example not in overlays]
            added += _record(brand, _best_per_frame(mine), frames, starts)
        return added

    @staticmethod
    def _examples(brands: Sequence[DetectedItem], frames: list[Frame]) -> list[_Example]:
        import cv2  # optional dependency, present wherever faces are analysed
        import numpy as np

        sift = cv2.SIFT.create()
        times = [f.timestamp_s for f in frames]
        examples = []
        shares = _shares([len(b.boxes) for b in brands])
        for index, brand in enumerate(brands):
            boxes = sorted(brand.boxes, key=lambda b: b.w * b.h, reverse=True)
            for box in evenly_sample(boxes, shares[index]):
                at = max(0, bisect_right(times, box.t_s) - 1)
                image = cv2.imread(frames[at].path)
                if image is None:
                    continue
                height, width = image.shape[:2]
                crop = image[int(box.y * height):int((box.y + box.h) * height),
                             int(box.x * width):int((box.x + box.w) * width)]
                if not crop.size:
                    continue
                points, descriptors = sift.detectAndCompute(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), None)
                if descriptors is None or len(points) < MIN_EXAMPLE_POINTS:
                    continue
                examples.append(_Example(index, crop.shape[1], crop.shape[0],
                                         np.array([p.pt for p in points], np.float32), descriptors))
        return examples

    @staticmethod
    def _frames_to_search(frames: list[Frame], starts: list[float], counted: list[set[int]],
                          searchable: set[int]) -> list[tuple[int, set[int]]]:
        """(frame position, brands to look for): a few frames of each shot a brand is not already counted in."""
        shots: dict[int, list[int]] = {}
        for position, frame in enumerate(frames):
            shots.setdefault(bisect_right(starts, frame.timestamp_s), []).append(position)
        wanted = []
        for shot, positions in shots.items():
            missing = {b for b in searchable if shot not in counted[b]}
            if missing:
                wanted += [(p, missing) for p in evenly_sample(positions, FRAMES_PER_SHOT)]
        return wanted

    @staticmethod
    def _search(frames: list[Frame], position: int, brands: set[int], examples: list[_Example]) -> list[_Hit]:
        import cv2
        import numpy as np

        image = cv2.imread(frames[position].path)
        if image is None:
            return []
        grey = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        points, descriptors = cv2.SIFT.create().detectAndCompute(grey, None)
        if descriptors is None or len(points) < MIN_MATCHES:
            return []
        looked_for = [i for i, e in enumerate(examples) if e.brand in brands]
        # One exact (brute-force) comparison for all the examples, so the same frames give the same answer.
        pairs = cv2.BFMatcher(cv2.NORM_L2).knnMatch(
            np.concatenate([examples[i].descriptors for i in looked_for]), descriptors, k=2)
        height, width = grey.shape
        picture = None
        hits, end = [], 0
        for i in looked_for:
            example = examples[i]
            start, end = end, end + len(example.descriptors)
            good = [p[0] for p in pairs[start:end] if len(p) == 2 and p[0].distance < MATCH_RATIO * p[1].distance]
            if len(good) < MIN_MATCHES:
                continue
            outline, inliers = _outline(example, np.array([example.points[m.queryIdx - start] for m in good]),
                                        np.array([points[m.trainIdx].pt for m in good], np.float32))
            if outline is None:
                continue
            x0, y0 = np.clip(outline.min(axis=0) / (width, height), 0.0, 1.0)
            x1, y1 = np.clip(outline.max(axis=0) / (width, height), 0.0, 1.0)
            if x1 <= x0 or y1 <= y0:
                continue
            if picture is None:
                picture = cv2.resize(grey, THUMBNAIL, interpolation=cv2.INTER_AREA).astype(np.float32)
            box = Box(t_s=frames[position].timestamp_s, x=round(float(x0), 4), y=round(float(y0), 4),
                      w=round(float(x1 - x0), 4), h=round(float(y1 - y0), 4))
            hits.append(_Hit(i, position, box, inliers, picture))
        return hits


def _shares(found: list[int]) -> list[int]:
    """How many examples each brand may use. A brand found only once or twice leaves its share to the others."""
    shares = [0] * len(found)
    left = MAX_EXAMPLES_ALL
    for done, index in enumerate(sorted(range(len(found)), key=found.__getitem__)):
        shares[index] = min(found[index], MAX_EXAMPLES, max(MIN_EXAMPLES, left // (len(found) - done)))
        left = max(0, left - shares[index])
    return shares


def _outline(example: _Example, source: Any, target: Any) -> tuple[Any, int]:
    """Where the example's corners land in the frame, and how many matches agree; (None, 0) if not believable."""
    import cv2
    import numpy as np

    homography, agree = cv2.findHomography(source, target, cv2.RANSAC, REPROJECTION_PX)
    if homography is None or int(agree.sum()) < MIN_MATCHES:
        return None, 0
    corners = np.array([[0, 0], [example.width, 0], [example.width, example.height], [0, example.height]],
                       np.float32)
    quad = cv2.perspectiveTransform(corners.reshape(-1, 1, 2), homography).reshape(4, 2)
    sides = [float(np.linalg.norm(quad[i] - quad[(i + 1) % 4])) for i in range(4)]
    if not cv2.isContourConvex(quad) or min(sides) < MIN_SIDE_PX:
        return None, 0
    shape = (sides[0] + sides[2]) / (sides[1] + sides[3]) / (example.width / example.height)
    if not 1 / SHAPE_TOLERANCE < shape < SHAPE_TOLERANCE:
        return None, 0
    return quad, int(agree.sum())


def _overlays(hits: list[_Hit]) -> set[int]:
    """Examples that are graphics over the picture: one spot on screen, matched over unrelated pictures."""
    import numpy as np

    by_example: dict[int, list[_Hit]] = {}
    for hit in hits:
        by_example.setdefault(hit.example, []).append(hit)
    overlays = set()
    for example, found in by_example.items():
        for anchor in found:
            pictures: list[Any] = []
            for hit in found:
                if _same_spot(anchor.box, hit.box) and all(
                        float(np.abs(hit.picture - seen).mean()) > DIFFERENT_PICTURE for seen in pictures):
                    pictures.append(hit.picture)
            if len(pictures) >= OVERLAY_PICTURES:
                overlays.add(example)
                break
    return overlays


def _same_spot(a: Box, b: Box) -> bool:
    return max(abs(a.x - b.x), abs(a.y - b.y), abs(a.x + a.w - b.x - b.w), abs(a.y + a.h - b.y - b.h)) <= SAME_SPOT


def _best_per_frame(hits: list[_Hit]) -> list[_Hit]:
    """Several examples usually match the same logo: keep the strongest match in each frame."""
    best: dict[int, _Hit] = {}
    for hit in hits:
        if hit.position not in best or hit.matches > best[hit.position].matches:
            best[hit.position] = hit
    return [best[p] for p in sorted(best)]


def _record(brand: DetectedItem, hits: list[_Hit], frames: list[Frame], starts: list[float]) -> int:
    if not hits:
        return 0
    shots = len(shots_at([h.box.t_s for h in hits], starts))
    brand.boxes = sorted([*brand.boxes, *(h.box for h in hits)], key=lambda b: b.t_s)
    brand.appearances = union_ranges([*brand.appearances, *appearance_ranges([h.position for h in hits], frames)])
    brand.max_frame_share = round(max([brand.max_frame_share or 0.0, *(h.box.w * h.box.h for h in hits)]), 4)
    brand.evidence = [*brand.evidence, Evidence(kind="logo_match", detail=(
        f"The same logo was also found in {shots} more camera shot(s) by matching its picture, on our own server"))]
    return shots
