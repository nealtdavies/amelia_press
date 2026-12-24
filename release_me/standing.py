"""Where an episode stands, in a few words and one line: what the project and episode pages show.

The line is the programme from start to finish. A mark is the first time something still waiting for a decision is
seen. Everything here is counted from the report and the review; nothing is judged.
"""

from __future__ import annotations

from dataclasses import dataclass

from .models import Job, JobStatus, Report
from .review import Bucket, ReviewState

MARK_STEP_PCT = 0.4  # marks closer than this would touch, so they are drawn as one


@dataclass(frozen=True)
class Standing:
    headline: str
    detail: str = ""
    needs_you: bool = False
    line: str = "off"  # off (nothing scanned), scan (under way), found (decisions waiting) or done
    marks: tuple[float, ...] = ()  # how far through the programme, in per cent
    signed_off: bool = False


def _marks(starts: list[float], duration_s: float) -> tuple[float, ...]:
    if duration_s <= 0:
        return ()
    marks: list[float] = []
    for at in sorted(round(100 * min(max(s / duration_s, 0.0), 1.0), 2) for s in starts):
        if not marks or at - marks[-1] >= MARK_STEP_PCT:
            marks.append(at)
    return tuple(marks)


def _reviewed(report: Report, state: ReviewState) -> Standing:
    waiting = [f for f in report.findings if state.buckets[f.finding_id] is Bucket.NEEDS_REVIEW]
    to_fix = state.overview.action_required
    fixing = f"{to_fix} need{'s' if to_fix == 1 else ''} action" if to_fix else ""
    if state.overview.complete:
        return Standing("Signed off", "Report ready to download", line="done", signed_off=True)
    if waiting:
        cleared = state.overview.cleared
        return Standing(f"{len(waiting)} to check", fixing or (f"{cleared} cleared" if cleared else "Ready for you"),
                        needs_you=True, line="found",
                        marks=_marks([f.appearances[0].start_s for f in waiting if f.appearances],
                                     report.media.duration_s))
    if to_fix:
        return Standing(fixing[0].upper() + fixing[1:], "Everything has been checked", needs_you=True, line="done")
    if any(c.signoff_stale for c in state.overview.categories):
        return Standing("Sign off again", "The list changed after it was signed", needs_you=True, line="done")
    return Standing("Ready to sign off", "Everything has been checked", needs_you=True, line="done")


def standing(job: Job | None, report: Report | None = None, state: ReviewState | None = None) -> Standing:
    """``report`` is the one the reviewer sees (their merges, the project's settings), with ``state`` for it."""
    if job is None:
        return Standing("No video yet")
    if job.status is JobStatus.COMPLETE and report is not None and state is not None:
        return _reviewed(report, state)
    return {
        JobStatus.AWAITING_PAYMENT: Standing("Ready to scan", "Start it when the forms are in", needs_you=True),
        JobStatus.QUEUED: Standing("Waiting to start", line="scan"),
        JobStatus.PROCESSING: Standing("Scanning", line="scan"),
        JobStatus.COMPLETE: Standing("Report not found", "Upload the video again", needs_you=True),
        JobStatus.FAILED: Standing("Scan failed", "Upload the video again", needs_you=True),
    }[job.status]
