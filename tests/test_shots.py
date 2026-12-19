"""PDF screenshots: choosing the frame, outlining the detection, priority and the cap."""

import base64
import io
from pathlib import Path

import pytest
from PIL import Image

from release_me.models import (
    Box,
    ClearanceStatus,
    Finding,
    FindingType,
    MediaInfo,
    Report,
    RuleFlag,
    Severity,
    TimeRange,
)
from release_me.review import ReviewStore
from release_me.shots import SHOT_WIDTH_PX, build_shots, frame_path, pick_shot, render_shot
from release_me.storage import JobStore

TIMES = [0.0, 2.0, 4.0, 6.0]


def _finding(fid="F1", ftype=FindingType.PERSON, boxes=(), attrs=None, flags=(), start=0.0):
    return Finding(
        finding_id=fid, finding_type=ftype, label=f"Item {fid}", confidence=0.9,
        clearance=ClearanceStatus.NEEDS_REVIEW, appearances=[TimeRange(start_s=start, end_s=start + 1)],
        attributes=attrs or {}, boxes=list(boxes),
        flags=[RuleFlag(rule_id=r, severity=s, message="m") for r, s in flags])


def _box(t, x=0.25, y=0.25, w=0.5, h=0.5):
    return Box(t_s=t, x=x, y=y, w=w, h=h)


def _frames(directory: Path, count=4, size=(960, 540)) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        Image.new("RGB", size, (0, 0, 0)).save(frame_path(directory, i), "JPEG")
    return directory


def test_picks_the_frame_of_the_largest_detection_and_its_boxes() -> None:
    small, large, other = _box(2.0, w=0.1, h=0.1), _box(4.0), _box(6.0)
    shot = pick_shot(_finding(boxes=[small, large, other, _box(4.0, x=0.0, w=0.1)]), TIMES)
    assert (shot.frame_index, shot.time_s) == (2, 4.0)
    assert len(shot.boxes) == 2 and all(b.t_s == 4.0 for b in shot.boxes)


def test_box_time_between_samples_uses_the_nearest_frame() -> None:
    assert pick_shot(_finding(boxes=[_box(4.9)]), TIMES).frame_index == 2  # 0.9 s from 4.0, 1.1 s from 6.0
    assert pick_shot(_finding(boxes=[_box(5.1)]), TIMES).frame_index == 3
    assert pick_shot(_finding(boxes=[_box(99.0)]), TIMES).frame_index == 3
    assert pick_shot(_finding(boxes=[_box(0.1)]), TIMES).frame_index == 0


def test_without_boxes_it_falls_back_to_the_thumbnail_and_draws_nothing() -> None:
    shot = pick_shot(_finding(ftype=FindingType.FACT, attrs={"thumbnail_frame": "1"}), TIMES)
    assert (shot.frame_index, shot.time_s, shot.boxes) == (1, 2.0, ())
    assert pick_shot(_finding(attrs={"thumbnail_frame": "9"}), TIMES).time_s is None  # unknown time


def test_older_reports_without_frame_times_use_the_thumbnail() -> None:
    shot = pick_shot(_finding(boxes=[_box(2.0)], attrs={"thumbnail_frame": "2"}), [])
    assert (shot.frame_index, shot.boxes) == (2, ())


@pytest.mark.parametrize("attrs", [{}, {"thumbnail_frame": "../etc"}, {"thumbnail_frame": "-1"}])
def test_nothing_to_show_gives_none(attrs) -> None:
    assert pick_shot(_finding(ftype=FindingType.MUSIC, attrs=attrs), TIMES) is None


def test_render_outlines_the_box_shrinks_the_frame_and_leaves_the_original_alone(tmp_path: Path) -> None:
    frames = _frames(tmp_path / "frames")
    original = frame_path(frames, 0).read_bytes()
    jpeg = render_shot(frame_path(frames, 0), (_box(0.0),), (231, 133, 138))
    image = Image.open(io.BytesIO(jpeg))
    assert image.format == "JPEG" and image.width == SHOT_WIDTH_PX and image.height == 270
    # left edge of the box (x = 25%): the category colour is drawn there, the rest stays black
    edge = image.getpixel((round(0.25 * image.width) + 1, image.height // 2))
    assert edge[0] > 150 and edge[1] > 70  # pinkish, not black
    assert max(image.getpixel((image.width // 2, image.height // 2))) < 40
    assert frame_path(frames, 0).read_bytes() == original


def _report(findings, frame_times=TIMES) -> Report:
    return Report(job_id="j1", title="T", provider_set="mock", findings=findings, frame_times=frame_times,
                  media=MediaInfo(duration_s=10, fps=25, has_audio=True))


def _state(tmp_path: Path, report: Report):
    jobs = JobStore(tmp_path)
    jobs.job_dir("j1").mkdir(parents=True, exist_ok=True)
    jobs.save_report(report)
    return ReviewStore(jobs).state(report)


def test_build_shots_skips_missing_files_and_missing_directory(tmp_path: Path) -> None:
    report = _report([_finding("F1", boxes=[_box(0.0)]), _finding("F2", boxes=[_box(2.0)])])
    state = _state(tmp_path, report)
    assert build_shots(report, state, None).images == {}
    frames = _frames(tmp_path / "frames", count=1)  # only frame 0 exists on disk
    shots = build_shots(report, state, frames)
    assert list(shots.images) == ["F1"] and shots.eligible == 1 and shots.omitted == 0
    assert shots.images["F1"].startswith("data:image/jpeg;base64,")
    assert shots.captions["F1"] == "frame at 00:00:00, detection outlined"
    base64.b64decode(shots.images["F1"].split(",", 1)[1], validate=True)


def test_cap_keeps_children_then_high_severity_and_says_how_many_were_left_out(tmp_path: Path) -> None:
    child = _finding("F1", boxes=[_box(0.0)], flags=(("HSE-01", Severity.HIGH),), start=9.0)
    high = _finding("F2", FindingType.LOGO, boxes=[_box(2.0)], flags=(("BRD-01", Severity.HIGH),), start=5.0)
    plain = _finding("F3", FindingType.LOGO, boxes=[_box(4.0)], start=0.0)
    report = _report([plain, high, child])
    state = _state(tmp_path, report)
    frames = _frames(tmp_path / "frames")
    shots = build_shots(report, state, frames, limit=2)
    assert list(shots.images) == ["F1", "F2"]  # child first, then the high-severity logo
    assert (shots.eligible, shots.omitted) == (3, 1)
    assert list(build_shots(report, state, frames, limit=10).images) == ["F1", "F2", "F3"]
