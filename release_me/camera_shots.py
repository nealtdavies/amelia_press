"""Which camera shot something is in, worked out from the frames already sampled.

``media.extract_frames`` takes a frame at every cut, and otherwise once every ``MAX_GAP_S`` seconds. So a frame
that follows the last one sooner than that can only be there because the picture cut: it starts a new shot.

Seeing a sign twice in one shot is one sighting to a viewer. Seeing it again after a cut is another, which is
what the prominence rules count (BRD-06, HSE-05).
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Sequence

from .models import DetectedItem, Frame

MAX_GAP_S = 2.0  # sampling interval inside a shot
SAME_SHOT_GAP_S = MAX_GAP_S - 0.05  # frame times are rounded; a gap this long means no cut was detected


def shot_starts(frames: Sequence[Frame]) -> list[float]:
    """The time each camera shot begins."""
    return [f.timestamp_s for k, f in enumerate(frames)
            if k == 0 or f.timestamp_s - frames[k - 1].timestamp_s < SAME_SHOT_GAP_S]


def shots_at(times: Iterable[float], starts: Sequence[float]) -> set[int]:
    """The camera shots that contain these moments."""
    return {bisect_right(starts, t) for t in times}


def count_shots(item: DetectedItem, starts: Sequence[float]) -> int:
    """How many different camera shots the item was seen in."""
    return len(shots_at([*(a.start_s for a in item.appearances), *(b.t_s for b in item.boxes)], starts))
