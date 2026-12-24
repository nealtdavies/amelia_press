"""Near-duplicate frame removal using a difference hash (dHash).

dHash: shrink to (size+1) x size greyscale, set one bit per pixel for
"brighter than right-hand neighbour", compare hashes by Hamming distance.
Algorithm as described by N. Krawetz ("Kind of Like That", hackerfactor.com)
and implemented in the ``imagehash`` library's ``dhash``.

Only frames that differ visually are sent to paid per-image APIs.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TypeVar

from PIL import Image

from .models import Frame, TimeRange

T = TypeVar("T")

HASH_SIZE = 16  # 256-bit hash: finer than the common 64-bit default, fewer false merges
DEFAULT_MAX_DISTANCE = 24  # ~9% of bits; conservative default, to be tuned on real footage
COVERAGE_INTERVAL_S = 10.0  # always keep at least one frame per interval, even if similar


def dhash(path: str, size: int = HASH_SIZE) -> int:
    with Image.open(path) as img:
        small = img.convert("L").resize((size + 1, size), Image.Resampling.LANCZOS)
        px = small.tobytes()  # mode "L": one byte per pixel, row-major
    bits = 0
    for row in range(size):
        for col in range(size):
            left = px[row * (size + 1) + col]
            right = px[row * (size + 1) + col + 1]
            bits = (bits << 1) | (left > right)
    return bits


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def unique_frames(
    frames: Sequence[Frame],
    max_distance: int = DEFAULT_MAX_DISTANCE,
    coverage_interval_s: float = COVERAGE_INTERVAL_S,
) -> list[Frame]:
    """Keep a frame if it differs from every frame kept so far, or if no frame
    has been kept for ``coverage_interval_s`` seconds.

    The coverage floor is a clearance safeguard: a similar-looking frame (same
    set, new contributor or prop) is never suppressed for long.

    Each frame returned carries ``until_s``: the time of the first later frame that looked different.
    """
    kept: list[tuple[int, Frame]] = []
    held = False  # is the last kept picture still on screen?
    for frame in frames:
        h = dhash(frame.path)
        if held:
            last_hash, last = kept[-1]
            kept[-1] = (last_hash, last.model_copy(update={"until_s": frame.timestamp_s}))
            held = hamming(h, last_hash) <= max_distance
        stale = not kept or frame.timestamp_s - kept[-1][1].timestamp_s >= coverage_interval_s
        if stale or all(hamming(h, k) > max_distance for k, _ in kept):
            kept.append((h, frame))
            held = True
    return [f for _, f in kept]


def evenly_sample(items: Sequence[T], limit: int) -> list[T]:
    """Pick ``limit`` items, such as frames, spread evenly across the programme."""
    if limit <= 0:
        return []
    if len(items) <= limit:
        return list(items)
    step = len(items) / limit
    return [items[int(i * step)] for i in range(limit)]


def appearance_ranges(positions: list[int], frames: list[Frame]) -> list[TimeRange]:
    """When something seen in these sampled frames was on screen.

    A sighting lasts until the next sampled frame, at most ``COVERAGE_INTERVAL_S`` later (near-identical frames are
    not analysed again), or until the picture is known to have changed (``Frame.until_s``) if that is sooner. That
    can over-state how long something was held, which errs towards flagging it, never under-state it.
    """
    ranges: list[TimeRange] = []
    ordered = sorted(set(positions))
    i = 0
    while i < len(ordered):
        j = i
        while j + 1 < len(ordered) and ordered[j + 1] == ordered[j] + 1:
            j += 1
        start = frames[ordered[i]].timestamp_s
        last = frames[ordered[j]].timestamp_s
        following = ordered[j] + 1
        end = min(frames[following].timestamp_s, last + COVERAGE_INTERVAL_S) if following < len(frames) else last
        until = frames[ordered[j]].until_s
        if until is not None:  # the picture is known to have changed by then
            end = min(end, max(until, last))
        ranges.append(TimeRange(start_s=start, end_s=max(end, last)))
        i = j + 1
    return ranges
