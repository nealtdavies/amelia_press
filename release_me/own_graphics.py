"""The programme's own title and end graphics are not third-party material.

A title card is a still image that web matching finds all over the internet (promotion, listings), and a
logo or artwork match inside it is the programme's own branding. When the programme's title is read from
the screen, matches that overlap that moment are set aside, and named in a notice.
"""

from __future__ import annotations

import re

from .corroboration import clock
from .models import DetectedItem, FindingType, TimeRange

# Words too short or common to identify a title.
_TITLE_STOPWORDS = frozenset({"the", "a", "an", "of", "to", "in", "on", "at", "and", "for", "with", "is"})


def title_tokens(title: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", title.casefold())
    distinctive = [w for w in words if w not in _TITLE_STOPWORDS]
    return distinctive or words


def own_graphics_windows(title: str, ocr_items: list[DetectedItem]) -> list[TimeRange]:
    """Moments where the screen text contains every distinctive word of the programme's title."""
    tokens = title_tokens(title)
    if not tokens:
        return []
    windows: list[TimeRange] = []
    for item in ocr_items:
        words = set(re.findall(r"[a-z0-9]+", item.label.casefold()))
        if all(t in words for t in tokens):
            windows.extend(item.appearances)
    return windows


def _overlaps(a: TimeRange, b: TimeRange) -> bool:
    return a.start_s <= b.end_s and b.start_s <= a.end_s


def remove_own_graphics(
    items: list[DetectedItem], windows: list[TimeRange], title: str,
) -> tuple[list[DetectedItem], list[str]]:
    """Drop logo and artwork appearances that fall inside the programme's own title graphics."""
    if not windows:
        return items, []
    kept: list[DetectedItem] = []
    removed: list[tuple[str, float]] = []
    for item in items:
        if item.finding_type not in (FindingType.LOGO, FindingType.ARTWORK):
            kept.append(item)
            continue
        outside = [a for a in item.appearances if not any(_overlaps(a, w) for w in windows)]
        if outside:
            item.appearances = outside
            item.boxes = [b for b in item.boxes if not any(w.start_s <= b.t_s <= w.end_s for w in windows)]
            kept.append(item)
        else:
            removed.append((item.label, item.appearances[0].start_s if item.appearances else 0.0))
    notices = []
    if removed:
        listed = "; ".join(f"{label} at {clock(t)}" for label, t in removed)
        notices.append(f"{len(removed)} match(es) were inside the programme's own title graphics (\"{title}\" is on "
                       f"screen) and were not reported: {listed}.")
    return kept, notices
