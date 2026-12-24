"""What comes before the programme on a master: line-up bars, the broadcast clock, and black.

Deliveries put them there by rule. The AS-11 specification that Channel 4 publishes with the DPP has line-up at
09:59:30:00, a clock at 09:59:50:00 for at least 7 seconds, then black until the programme at 10:00:00:00. RTE asks for
90 seconds of bars, black, a countdown clock of at least 20 seconds, then black. So the order is always bars, clock,
programme, and either of the first two may be missing.

None of it is programme, so none of it is searched for faces, logos or facts. Leaving real programme out would be far
worse than leaving a clock in, so a still picture counts as a clock only when its wording says so, or when it sits
between bars and black with nobody in it.

Bars are recognised by their order of colours, which is the same in EBU and SMPTE bars at 75% and 100%: yellow, cyan,
green, magenta, red, blue (EBU Tech 3325 / ITU-R BT.471; SMPTE EG 1 and RP 219).
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import groupby
from statistics import median

from PIL import Image

from .models import Frame, TimeRange

LINEUP_MAX_S = 240.0  # the longest published layout (RTE's) is a little over two minutes
CLOCK_MIN_S = 5.0  # the shortest published clock is 7 s, less a sampling gap at each end
JOIN_S = 1.5  # black this soon after the clock or the bars belongs to them
# As ffmpeg's blackdetect filter defines a black picture by default: 98% of it below 10% brightness.
BLACK_LEVEL = 26
BLACK_SHARE = 0.98
# Two pictures of a clock differ only where the hand or the digits moved.
CHANGE_LEVEL = 25
CLOCK_CHANGE_MAX = 0.08
_SMALL = (96, 54)
_ORDER = ("yellow", "cyan", "green", "magenta", "red", "blue")
_ROWS = (0.12, 0.2, 0.28, 0.36, 0.44)  # above the lower patterns of SMPTE bars
_ROWS_NEEDED = 3  # a company name is often laid over part of the bars


@dataclass(frozen=True)
class Lineup:
    """The opening of a file, judged from its pictures alone. ``clock`` is only a candidate until it is read."""

    bars: TimeRange | None
    clock: TimeRange | None
    clock_frame: Frame | None
    black_after_clock: bool
    start_without_clock_s: float  # where the programme starts if the candidate is not a clock
    start_after_clock_s: float


def _colour(r: int, g: int, b: int) -> str:
    high, low = max(r, g, b), min(r, g, b)
    if high < 60:
        return "black"
    if high - low < 0.25 * high:
        return "grey"
    level = (high + low) / 2
    lit = (r > level, g > level, b > level)
    return {(True, True, False): "yellow", (False, True, True): "cyan", (False, True, False): "green",
            (True, False, True): "magenta", (True, False, False): "red", (False, False, True): "blue"}[lit]


def is_bars(path: str) -> bool:
    """Colour bars: the six colours in their standard order, each about as wide as the next."""
    with Image.open(path) as picture:
        small = picture.convert("RGB").resize((192, 108), Image.Resampling.BOX)
    good = 0
    for row in _ROWS:
        y = round(row * small.height)
        line = [_colour(*small.getpixel((x, y))) for x in range(small.width)]  # type: ignore[misc]
        # A run of one or two points is the soft edge between two bars.
        runs = [(name, n) for name, n in ((k, len(list(g))) for k, g in groupby(line)) if n > 2]
        names = tuple(name for name, _ in runs)
        for i in range(len(runs) - len(_ORDER) + 1):
            if names[i:i + len(_ORDER)] == _ORDER:
                widths = [n for _, n in runs[i:i + len(_ORDER)]]
                middle = median(widths)
                good += all(0.6 * middle <= w <= 1.6 * middle for w in widths)
                break
    return good >= _ROWS_NEEDED


def _grey(path: str) -> bytes:
    with Image.open(path) as picture:
        return picture.convert("L").resize(_SMALL, Image.Resampling.BOX).tobytes()


def is_black(grey: bytes) -> bool:
    return sum(v < BLACK_LEVEL for v in grey) >= BLACK_SHARE * len(grey)


def changed_share(a: bytes, b: bytes) -> float:
    return sum(abs(x - y) > CHANGE_LEVEL for x, y in zip(a, b, strict=True)) / len(a)


def _black_until(t: float, black: list[TimeRange]) -> float | None:
    """The end of the black that begins at about ``t``, if there is one."""
    ends = [b.end_s for b in black if b.start_s - JOIN_S <= t <= b.end_s]
    return max(ends, default=None)


def find_lineup(frames: list[Frame], black: list[TimeRange] | None) -> Lineup | None:
    """Look at the opening pictures. ``black`` is every black stretch in the opening (``media.black_spans``), or
    ``None`` where they have not been measured: then any still opening counts as one to look into."""
    opening = [f for f in frames if f.timestamp_s <= LINEUP_MAX_S]
    if not opening:
        return None
    greys = [_grey(f.path) for f in opening]
    dark = [is_black(g) for g in greys]

    def ends(i: int) -> float:
        """When picture ``i`` stops being the one on screen, as far as the samples show."""
        until = opening[i + 1].timestamp_s if i + 1 < len(opening) else opening[i].timestamp_s
        cut = [b.start_s for b in black or [] if opening[i].timestamp_s < b.start_s < until]
        return min([until, *cut])

    at = 0
    while at < len(opening) and dark[at]:
        at += 1
    first = at
    while at < len(opening) and is_bars(opening[at].path):
        at += 1
    bars = TimeRange(start_s=opening[first].timestamp_s, end_s=ends(at - 1)) if at > first else None
    start = 0.0
    if bars is not None:
        start = _black_until(bars.end_s, black or []) or bars.end_s
    while at < len(opening) and dark[at]:
        at += 1
    held = at
    while (at + 1 < len(opening) and not dark[at + 1]
           and changed_share(greys[at], greys[at + 1]) <= CLOCK_CHANGE_MAX):
        at += 1
    clock = None
    if held < len(opening):
        clock = TimeRange(start_s=opening[held].timestamp_s, end_s=ends(at))
        if clock.end_s - clock.start_s < CLOCK_MIN_S or at + 1 >= len(opening):
            clock = None  # too short, or it never changes in the whole opening: a still programme, not a clock
    after = _black_until(clock.end_s, black or []) if clock else None
    if clock is not None and bars is None and after is None and black is not None:
        clock = None  # with neither bars before it nor black after it, a still opening is just the programme
    if bars is None and clock is None:
        return None
    return Lineup(bars=bars, clock=clock, clock_frame=opening[(held + at) // 2] if clock else None,
                  black_after_clock=after is not None, start_without_clock_s=start,
                  start_after_clock_s=(after or clock.end_s) if clock else start)
