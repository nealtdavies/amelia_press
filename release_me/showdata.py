"""The file's own facts, in the order a person checking a delivery wants them. Used by the web report and the PDF."""

from __future__ import annotations

import re

from .models import Report


def clock_time(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def timecode_at(first: str | None, seconds: float, fps: float | None) -> str | None:
    """The file's timecode ``seconds`` after its first frame, where that can be worked out exactly: a whole number of
    frames a second, and no dropped frame numbers (written with a semicolon)."""
    if not first or not fps or ";" in first or "." in first or abs(fps - round(fps)) > 1e-6:
        return None
    rate = round(fps)
    h, m, s, f = map(int, re.findall(r"\d+", first))
    frames = ((h * 60 + m) * 60 + s) * rate + f + round(seconds * rate)
    whole, f = divmod(frames, rate)
    return f"{whole // 3600 % 24:02d}:{whole // 60 % 60:02d}:{whole % 60:02d}:{f:02d}"


def file_facts(report: Report) -> list[tuple[str, str]]:
    media, show = report.media, report.show_data
    facts: list[tuple[str, str]] = []
    if show is not None:
        begins = clock_time(show.programme_start_s) + " into the file"
        first_frame = report.frame_times[0] if report.frame_times else 0.0  # often a little after zero
        if code := timecode_at(media.timecode, show.programme_start_s - first_frame, media.fps):
            begins += f", timecode {code}"
        facts.append(("Programme starts", begins))
        facts.append(("Programme runs", clock_time(max(0.0, media.duration_s - show.programme_start_s))))
        facts.append(("Line-up bars", f"{clock_time(show.bars.start_s)} to {clock_time(show.bars.end_s)}"
                      if show.bars else "None"))
        facts.append(("Clock", f"{clock_time(show.clock.start_s)} to {clock_time(show.clock.end_s)}"
                      if show.clock else "None"))
    facts.append(("Whole file", clock_time(media.duration_s)))
    if media.timecode:
        facts.append(("First timecode", media.timecode))
    if media.width and media.height:
        facts.append(("Picture", f"{media.width} \u00d7 {media.height}"
                      + (f", {media.fps:.4g} frames a second" if media.fps else "")))
    if media.bitrate_bps:
        facts.append(("Bitrate", f"{media.bitrate_bps / 1e6:.1f} Mbps"))
    facts.append(("Sound", "Yes" if media.has_audio else "None"))
    return facts


def clock_note(report: Report) -> str | None:
    """Why there is nothing from a clock to show, or ``None`` when there is."""
    show = report.show_data
    if show is None:
        return "This scan was made before bars and clocks were looked for."
    if show.clock is None:
        return "There is no broadcast clock at the start of this file."
    if show.unread:
        return f"There is a clock, but its words were not read. {show.unread}"
    if not show.fields and not show.other_text:
        return "There is a clock, but no words could be made out on it."
    return None
