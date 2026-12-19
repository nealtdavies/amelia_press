"""Upload checks that run before payment: programme length and picture quality.

Length is a hard limit. Quality is advice: a low bitrate gets a warning, never a refusal,
because the customer may only have a compressed copy and can still want the report.

The bitrate thresholds are product settings (``RELEASE_ME_MIN_BITRATE_MBPS``, default 8, and
``RELEASE_ME_RECOMMENDED_BITRATE_MBPS``, default 10), not technical constants. Anything at or
above the minimum passes, including files above the recommended rate.
"""

from __future__ import annotations

from .models import MediaInfo, QualityCheck, QualityStatus


class IntakeError(ValueError):
    """The upload cannot be accepted; the message is shown to the customer."""


def _hms(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 3600}:{total % 3600 // 60:02d}:{total % 60:02d}"


def check_duration(info: MediaInfo, max_duration_s: float) -> None:
    if info.duration_s <= 0:
        raise IntakeError("The programme's length could not be read from the file, so it cannot be priced.")
    if info.duration_s > max_duration_s:
        raise IntakeError(
            f"The programme is {_hms(info.duration_s)} long; the maximum is {_hms(max_duration_s)}."
        )


def assess_quality(info: MediaInfo, file_bytes: int, minimum_mbps: float,
                   recommended_mbps: float) -> QualityCheck:
    """Tick (>= minimum), warning (< minimum) or unknown. Uses the file's declared bitrate and
    falls back to size divided by duration, which also counts the audio."""
    bps = info.bitrate_bps
    if not bps and info.duration_s > 0 and file_bytes > 0:
        bps = round(file_bytes * 8 / info.duration_s)
    common = {"minimum_mbps": minimum_mbps, "recommended_mbps": recommended_mbps}
    if not bps:
        return QualityCheck(status=QualityStatus.UNKNOWN, mbps=None, **common,
                            message="The file's bitrate could not be measured, so its quality "
                                    f"was not checked ({recommended_mbps:g} Mbps is recommended).")
    mbps = round(bps / 1_000_000, 2)
    if mbps >= minimum_mbps:
        return QualityCheck(status=QualityStatus.OK, mbps=mbps, **common,
                            message=f"Bitrate {mbps:g} Mbps meets the {minimum_mbps:g} Mbps minimum "
                                    f"({recommended_mbps:g} Mbps recommended).")
    return QualityCheck(
        status=QualityStatus.LOW, mbps=mbps, **common,
        message=f"Bitrate {mbps:g} Mbps is below the {minimum_mbps:g} Mbps minimum "
                f"({recommended_mbps:g} Mbps recommended). Small logos, artwork and distant faces "
                "may be missed. You can still continue.",
    )
