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
from release_me.shots import (
    CARD_ASPECT,
    CARD_WIDTH_PX,
    SHOT_WIDTH_PX,
    build_shots,
    close_up,
    crop_frame,
    frame_path,
    pick_shot,
    render_shot,
)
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


# ---- children are blacked out

def _white_frames(directory: Path, count=4, size=(960, 540)) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        Image.new("RGB", size, (255, 255, 255)).save(frame_path(directory, i), "JPEG")
    return directory


def _decode(data_uri: str) -> Image.Image:
    return Image.open(io.BytesIO(base64.b64decode(data_uri.split(",", 1)[1])))


def _luma(image: Image.Image, fx: float, fy: float) -> int:
    return max(image.getpixel((round(fx * (image.width - 1)), round(fy * (image.height - 1)))))


CHILD_FLAG = (("CHD-01", Severity.HIGH),)


def test_render_fills_redacted_boxes_solid_black_with_padding(tmp_path: Path) -> None:
    frames = _white_frames(tmp_path / "frames")
    face = _box(0.0, x=0.4, y=0.4, w=0.2, h=0.2)
    image = Image.open(io.BytesIO(render_shot(frame_path(frames, 0), (), (231, 133, 138), (face,))))
    assert _luma(image, 0.5, 0.5) < 15  # centre of the face
    assert _luma(image, 0.385, 0.5) < 15  # inside the 25% padding (0.4 - 0.05 = 0.35)
    assert _luma(image, 0.30, 0.5) > 240 and _luma(image, 0.5, 0.30) > 240  # outside it, untouched


def test_a_child_findings_own_picture_has_the_face_blacked_out(tmp_path: Path) -> None:
    child = _finding("F1", boxes=[_box(2.0, x=0.4, y=0.4, w=0.2, h=0.2)], flags=CHILD_FLAG)
    report = _report([child])
    state = _state(tmp_path, report)
    shots = build_shots(report, state, _white_frames(tmp_path / "frames"))
    assert _luma(_decode(shots.images["F1"]), 0.5, 0.5) < 15
    assert shots.captions["F1"] == "frame at 00:00:02, detection outlined, possible under-18 faces blacked out"


def test_a_child_in_the_background_of_another_finding_is_blacked_out_too(tmp_path: Path) -> None:
    child = _finding("F1", boxes=[_box(4.0, x=0.7, y=0.1, w=0.2, h=0.2)], flags=CHILD_FLAG)
    logo = _finding("F2", FindingType.LOGO, boxes=[_box(4.0, x=0.05, y=0.6, w=0.2, h=0.2)])
    elsewhere = _finding("F3", FindingType.LOGO, boxes=[_box(0.0, x=0.05, y=0.6, w=0.2, h=0.2)])
    report = _report([child, logo, elsewhere])
    state = _state(tmp_path, report)
    shots = build_shots(report, state, _white_frames(tmp_path / "frames"))
    same_frame, other_frame = _decode(shots.images["F2"]), _decode(shots.images["F3"])
    assert _luma(same_frame, 0.8, 0.2) < 15 and _luma(other_frame, 0.8, 0.2) > 240
    assert "blacked out" in shots.captions["F2"] and "blacked out" not in shots.captions["F3"]


def test_a_child_with_no_box_to_cover_gets_no_picture(tmp_path: Path) -> None:
    child = _finding("F1", attrs={"thumbnail_frame": "1"}, flags=CHILD_FLAG)
    adult = _finding("F2", FindingType.FACT, attrs={"thumbnail_frame": "1"})
    report = _report([child, adult])
    state = _state(tmp_path, report)
    shots = build_shots(report, state, _white_frames(tmp_path / "frames"))
    assert list(shots.images) == ["F2"] and shots.eligible == 1


WIDE = 16 / 9


@pytest.mark.parametrize("box", [_box(2.0, 0.45, 0.4, 0.05, 0.1), _box(2.0, 0.0, 0.0, 0.1, 0.2),
                                 _box(2.0, 0.9, 0.85, 0.1, 0.15), _box(2.0, 0.1, 0.4, 0.8, 0.1)])
def test_a_close_up_holds_the_whole_subject_and_stays_inside_the_frame(box) -> None:
    for kind in (FindingType.PERSON, FindingType.LOGO):
        shot = close_up(_finding(ftype=kind, boxes=[box]), TIMES, WIDE)
        left, top, width, height = shot.area
        assert shot.frame_index == 1 and min(left, top) >= 0
        assert left + width <= 1 + 1e-9 and top + height <= 1 + 1e-9
        assert left <= box.x + 1e-9 and top <= box.y + 1e-9
        assert left + width >= box.x + box.w - 1e-9 and top + height >= box.y + box.h - 1e-9
        assert (shot.mark is None) is (kind is FindingType.PERSON)  # a face needs no pointing out


def test_a_close_up_has_the_shape_of_a_card() -> None:
    _, _, width, height = close_up(_finding(boxes=[_box(0.0, 0.4, 0.4, 0.1, 0.2)]), TIMES, WIDE).area
    assert width * WIDE / height == pytest.approx(CARD_ASPECT)


def test_a_close_up_prefers_the_frame_the_scan_found_clearest() -> None:
    boxes = [_box(0.0, 0.1, 0.1, 0.3, 0.4), _box(4.0, 0.6, 0.3, 0.1, 0.2)]  # nearer the camera at 0 s, clearer at 4 s
    assert close_up(_finding(boxes=boxes, attrs={"thumbnail_frame": "2"}), TIMES, WIDE).frame_index == 2
    assert close_up(_finding(boxes=boxes), TIMES, WIDE).frame_index == 0


def test_a_close_up_without_a_position_shows_the_whole_frame_or_nothing() -> None:
    whole = close_up(_finding(attrs={"thumbnail_frame": "3"}), TIMES, WIDE)
    assert (whole.frame_index, whole.area, whole.mark) == (3, (0.0, 0.0, 1.0, 1.0), None)
    assert close_up(_finding(), TIMES, WIDE) is None


def test_cropping_a_frame_gives_a_small_picture(tmp_path: Path) -> None:
    frames = _frames(tmp_path, 1, (1920, 1080))
    image = Image.open(io.BytesIO(crop_frame(frame_path(frames, 0), (0.25, 0.25, 0.5, 0.5))))
    assert image.width == CARD_WIDTH_PX and image.height == 225
    assert Image.open(io.BytesIO(crop_frame(frame_path(frames, 0), (1.0, 1.0, 0.001, 0.001)))).size  # never empty
