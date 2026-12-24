"""FFmpeg/FFprobe wrappers: probing, keyframe sampling and audio extraction.

References:
  * select filter, ``scene`` and ``prev_selected_t`` variables, showinfo:
    https://ffmpeg.org/ffmpeg-filters.html
  * blackdetect filter: https://ffmpeg.org/ffmpeg-filters.html#blackdetect
  * ``-fps_mode`` (replaces deprecated ``-vsync``): https://ffmpeg.org/ffmpeg.html
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

from .camera_shots import MAX_GAP_S
from .models import Frame, MediaInfo, TimeRange

_PTS_TIME = re.compile(r"pts_time:\s*([0-9.]+)")
_TIMECODE = re.compile(r"\d{2}:\d{2}:\d{2}[:;.]\d{2}")
_BLACK = re.compile(r"black_start:\s*([0-9.]+)\s+black_end:\s*([0-9.]+)")
BLACK_MIN_S = 0.5  # deliveries leave two seconds or more between the clock and the programme


class MediaError(RuntimeError):
    """Raised when a media file cannot be read or processed."""


def _require(binary: str) -> str:
    path = shutil.which(binary)
    if path is None:
        raise MediaError(f"Required binary '{binary}' not found on PATH")
    return path


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        tail = "\n".join(result.stderr.strip().splitlines()[-5:])
        raise MediaError(f"{Path(cmd[0]).name} failed ({result.returncode}): {tail}")
    return result


def _parse_rate(rate: str | None) -> float | None:
    if not rate or rate == "0/0":
        return None
    num, _, den = rate.partition("/")
    try:
        return float(num) / float(den or 1)
    except (ValueError, ZeroDivisionError):
        return None


def probe(video: Path) -> MediaInfo:
    """Return duration, geometry and audio presence for ``video``."""
    result = _run(
        [
            _require("ffprobe"), "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", str(video),
        ]
    )
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if vstream is None:
        raise MediaError("No video stream found")
    duration = float(data.get("format", {}).get("duration") or vstream.get("duration") or 0)
    # ffprobe reports bit_rate as a string, and omits it where the container does not store it
    # (it is typically absent per stream in MKV and WebM). Prefer the video stream's own figure.
    declared = vstream.get("bit_rate") or data.get("format", {}).get("bit_rate")
    return MediaInfo(
        duration_s=duration,
        bitrate_bps=int(declared) if declared and str(declared).isdigit() else None,
        width=vstream.get("width"),
        height=vstream.get("height"),
        fps=_parse_rate(vstream.get("avg_frame_rate")),
        has_audio=any(s.get("codec_type") == "audio" for s in streams),
        timecode=next((str(tags["timecode"]) for part in (vstream, *streams, data.get("format", {}))
                       if _TIMECODE.fullmatch(str((tags := part.get("tags", {})).get("timecode", "")))), None),
    )


def extract_frames(
    video: Path, out_dir: Path, scene_threshold: float = 0.15, max_gap_s: float = MAX_GAP_S
) -> list[Frame]:
    """Sample a frame at every scene change, and at least every ``max_gap_s`` seconds.

    FFmpeg's documentation suggests a threshold of 0.3 to 0.5. One of the four test programmes never scored above
    0.35, so at 0.4 none of its cuts was found. In all four, the number of cuts settles between 0.2 and 0.1.

    The periodic floor ensures static shots (e.g. a logo held on screen) are
    still analysed even when no scene change occurs.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    expr = (
        f"gt(scene\\,{scene_threshold})"
        f"+isnan(prev_selected_t)"
        f"+gte(t-prev_selected_t\\,{max_gap_s})"
    )
    result = _run(
        [
            _require("ffmpeg"), "-hide_banner", "-nostdin", "-y", "-i", str(video),
            "-vf", f"select='{expr}',showinfo",
            "-fps_mode", "passthrough", "-q:v", "3",
            str(out_dir / "frame_%06d.jpg"),
        ]
    )
    timestamps = [float(m.group(1)) for m in _PTS_TIME.finditer(result.stderr)]
    paths = sorted(out_dir.glob("frame_*.jpg"))
    if len(paths) != len(timestamps):
        raise MediaError(
            f"Frame/timestamp mismatch: {len(paths)} files, {len(timestamps)} timestamps"
        )
    return [
        Frame(index=i, timestamp_s=ts, path=str(p))
        for i, (p, ts) in enumerate(zip(paths, timestamps, strict=True))
    ]


def black_spans(video: Path, until_s: float) -> list[TimeRange]:
    """Every black stretch of ``BLACK_MIN_S`` or more in the first ``until_s`` seconds, to the frame."""
    result = _run([_require("ffmpeg"), "-hide_banner", "-nostdin", "-t", f"{until_s:g}", "-i", str(video), "-an", "-vf",
                   f"blackdetect=d={BLACK_MIN_S:g}", "-f", "null", "-"])
    return [TimeRange(start_s=float(a), end_s=float(b)) for a, b in _BLACK.findall(result.stderr)]


def make_proxy(video: Path, out_path: Path, height: int = 480) -> Path:
    """Write a small H.264/AAC review copy that browsers can scrub.

    Never upscales. ``+faststart`` moves the index to the front so playback and
    seeking work over HTTP range requests. Audio is optional in the source.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".part.mp4")
    try:
        _run(
            [
                _require("ffmpeg"), "-hide_banner", "-nostdin", "-y", "-i", str(video),
                "-map", "0:v:0", "-map", "0:a:0?",
                "-vf", f"scale=-2:'min({int(height)},ih)',format=yuv420p",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "30",
                "-c:a", "aac", "-ac", "1", "-b:a", "64k",
                "-movflags", "+faststart", str(tmp),
            ]
        )
        tmp.replace(out_path)
    finally:
        tmp.unlink(missing_ok=True)
    return out_path


def extract_audio(video: Path, out_path: Path) -> Path:
    """Extract a 16 kHz mono PCM WAV suitable for speech and music recognition."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    _run(
        [
            _require("ffmpeg"), "-hide_banner", "-nostdin", "-y", "-i", str(video),
            "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(out_path),
        ]
    )
    return out_path
