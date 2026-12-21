"""Music identification: one vendor-neutral result format and the provider built on it.

A *recogniser* wraps one vendor's service (``providers/audd_music.py``) and returns
:class:`MusicMatch` objects. :class:`MusicProvider` merges them into cues and turns
them into report findings. Swapping vendors therefore touches one adapter only,
and the evaluation harness (``music_eval.py``) scores any recogniser the same way.

What a vendor does not return is reported as missing, never guessed: a cue with
no composer or publisher says so in the report, because the clearance question
("who wrote this and who publishes it?") cannot be answered from a title alone.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol, runtime_checkable

from .models import DetectedItem, Evidence, FindingType, TimeRange

log = logging.getLogger(__name__)

CATALOG_PUBLIC = "public"   # the vendor's own database
CATALOG_CUSTOM = "custom"   # a catalogue the customer or Release Me uploaded

# Seconds between two matches of the same track that still count as one cue.
# AudD scans in 12-second fragments (audd-python 1.5.18, models.EnterpriseMatch),
# so consecutive fragments of one continuous track touch or nearly touch.
CUE_MERGE_GAP_S = 15.0

# Confidence shown when a vendor returns a match but no score (AudD returns no
# score below its Startup plan). A placeholder to be tuned with the evaluation
# harness on real clips, not a measured probability.
UNSCORED_CONFIDENCE = 0.5

RIGHTS_HOLDER_MISSING = (
    "Composer and publisher were not returned by the music service. "
    "Confirm both with the production music library, the cue sheet or the PRO."
)


class MusicServiceError(RuntimeError):
    """A recogniser could not complete (network, authentication, quota, bad reply)."""


@dataclass(frozen=True)
class MusicMatch:
    """One identified stretch of music, in a vendor-neutral shape."""

    vendor: str
    title: str | None = None
    artist: str | None = None
    start_s: float | None = None
    end_s: float | None = None
    album: str | None = None
    label: str | None = None
    isrc: str | None = None
    upc: str | None = None
    composers: tuple[str, ...] = ()
    publishers: tuple[str, ...] = ()
    score: float | None = None        # the vendor's own score, on the vendor's own scale
    confidence: float | None = None   # 0..1, set only where the vendor's scale is known
    catalog: str = CATALOG_PUBLIC
    custom_id: int | None = None      # the id we gave a track in a custom catalogue

    @property
    def identity(self) -> str:
        """Key under which fragments of the same track are merged."""
        if self.custom_id is not None:
            return f"custom:{self.custom_id}"
        if self.isrc:
            return f"isrc:{self.isrc.strip().upper()}"
        return f"name:{norm_text(self.title)}|{norm_text(self.artist)}"

    @property
    def identified(self) -> bool:
        return bool(self.title or self.artist or self.custom_id is not None)


@runtime_checkable
class MusicRecogniser(Protocol):
    """A vendor adapter. Raises :class:`MusicServiceError` if it cannot complete."""

    vendor: str

    def identify(self, audio_path: Path) -> list[MusicMatch]: ...


def norm_text(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _fill(base: MusicMatch, other: MusicMatch) -> MusicMatch:
    """``base`` with any field it lacks taken from ``other``."""
    gaps = {name: getattr(other, name) for name in
            ("title", "artist", "album", "label", "isrc", "upc", "composers", "publishers")
            if not getattr(base, name) and getattr(other, name)}
    return replace(base, **gaps) if gaps else base


def _span(m: MusicMatch) -> tuple[float, float]:
    """Start and end of a timed match; a match with no end ends where it starts."""
    if m.start_s is None:
        raise ValueError("a match with no start time cannot be placed")
    return m.start_s, m.end_s if m.end_s is not None else m.start_s


def merge_cues(matches: list[MusicMatch], gap_s: float = CUE_MERGE_GAP_S) -> list[MusicMatch]:
    """Join fragments of one track into cues, ordered by start time.

    Two matches merge when they are the same track and the second starts no more
    than ``gap_s`` after the first ends, so a track that plays, stops, and returns
    later stays two cues. Matches with no timing cannot be placed, so they are only
    de-duplicated by track.
    """
    timed = sorted((m for m in matches if m.start_s is not None and m.identified), key=_span)
    cues: list[MusicMatch] = []
    open_cue: dict[str, int] = {}   # identity -> index in ``cues`` of its latest cue
    for m in timed:
        start, end = _span(m)
        idx = open_cue.get(m.identity)
        if idx is not None:
            cur = cues[idx]
            cur_start, cur_end = _span(cur)
            if start - cur_end <= gap_s:
                cues[idx] = replace(
                    _fill(cur, m), start_s=min(cur_start, start), end_s=max(cur_end, end),
                    score=max((s for s in (cur.score, m.score) if s is not None), default=None),
                    confidence=max((c for c in (cur.confidence, m.confidence) if c is not None),
                                   default=None))
                continue
        open_cue[m.identity] = len(cues)
        cues.append(replace(m, end_s=end))
    seen = {c.identity for c in cues}
    for m in matches:
        if m.start_s is None and m.identified and m.identity not in seen:
            seen.add(m.identity)
            cues.append(m)
    return cues


def _label(m: MusicMatch) -> str:
    if m.title and m.artist:
        return f"{m.title} — {m.artist}"
    if m.title or m.artist:
        return m.title or m.artist or ""
    return f"Custom catalogue track {m.custom_id}"


def to_detected_item(m: MusicMatch, duration_s: float) -> DetectedItem:
    """Turn a cue into a report finding, never filling in what the vendor left out."""
    attrs: dict[str, str] = {
        "category": "custom_catalogue" if m.catalog == CATALOG_CUSTOM else "identified_recording",
        "catalog": m.catalog,
        "vendor": m.vendor,
    }
    for key, value in (("title", m.title), ("artist", m.artist), ("album", m.album),
                       ("label", m.label), ("isrc", m.isrc), ("upc", m.upc),
                       ("composer", "; ".join(m.composers)),
                       ("publisher", "; ".join(m.publishers))):
        if value:
            attrs[key] = value
    if m.custom_id is not None:
        attrs["custom_id"] = str(m.custom_id)
    if m.score is not None:
        attrs["vendor_score"] = f"{m.score:g}"
    if not (m.composers or m.publishers):
        attrs["rights_holders"] = RIGHTS_HOLDER_MISSING
    detail = f"{m.vendor} fingerprint match ({m.catalog} catalogue)"
    if m.score is not None:
        detail += f", vendor score {m.score:g}"
    else:
        detail += ", no vendor score returned"
    appearances: list[TimeRange] = []
    if m.start_s is not None:
        start = min(max(m.start_s, 0.0), duration_s)
        end = min(max(m.end_s if m.end_s is not None else start, start), duration_s)
        appearances.append(TimeRange(start_s=round(start, 2), end_s=round(end, 2)))
    confidence = m.confidence if m.confidence is not None else UNSCORED_CONFIDENCE
    return DetectedItem(
        label=_label(m), finding_type=FindingType.MUSIC, confidence=confidence,
        appearances=appearances, attributes=attrs,
        evidence=[Evidence(kind="fingerprint", detail=detail)],
    )


class MusicProvider:
    """Pipeline audio provider backed by any :class:`MusicRecogniser`.

    If the vendor fails, the provider returns nothing but records a notice: an empty
    music list must never be read as "no music was used".
    """

    def __init__(self, recogniser: MusicRecogniser, merge_gap_s: float = CUE_MERGE_GAP_S) -> None:
        self.recogniser = recogniser
        self.name = f"music-{recogniser.vendor}"
        self.merge_gap_s = merge_gap_s
        self.notices: list[str] = []

    def analyse(
        self, audio_path: Path | None, duration_s: float, max_requests: int
    ) -> list[DetectedItem]:
        self.notices = []
        if audio_path is None:
            return []
        vendor = self.recogniser.vendor
        if max_requests <= 0:
            self.notices.append(f"Music was NOT checked: the budget left no allowance for {vendor}.")
            return []
        try:
            matches = self.recogniser.identify(audio_path)
        except MusicServiceError as exc:
            log.warning("music identification by %s failed: %s", vendor, exc)
            self.notices.append(f"Music was NOT checked: {vendor} could not complete ({exc}). "
                                "Review the music manually.")
            return []
        return [to_detected_item(c, duration_s) for c in merge_cues(matches, self.merge_gap_s)]
