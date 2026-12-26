"""CHD-08: faces of anyone not confirmed adult are blacked out before a frame leaves the server."""

from pathlib import Path

import pytest
from PIL import Image

from release_me.masking import FACE_MASK_PAD, mask_frames, mask_rect, must_mask
from release_me.models import AgeBand, Box, Frame, PersonCandidate, TimeRange


def _person(band, *boxes, track="t") -> PersonCandidate:
    return PersonCandidate(track_id=track, appearances=[TimeRange(start_s=0, end_s=1)], age_band=band,
                           boxes=list(boxes))


def _frames(directory: Path, times=(0.0, 2.0, 4.0)) -> list[Frame]:
    directory.mkdir(parents=True, exist_ok=True)
    out = []
    for i, t in enumerate(times):
        path = directory / f"frame_{i + 1:06d}.jpg"
        Image.new("RGB", (200, 100), (255, 255, 255)).save(path, "JPEG")
        out.append(Frame(index=i, timestamp_s=t, path=str(path)))
    return out


def _is_black(path: str, fx: float, fy: float) -> bool:
    with Image.open(path) as img:
        return max(img.convert("RGB").getpixel((round(fx * (img.width - 1)), round(fy * (img.height - 1))))) < 25


def test_only_a_confirmed_adult_is_left_uncovered() -> None:
    assert not must_mask(_person(AgeBand.ADULT))
    for band in (AgeBand.UNKNOWN, AgeBand.UNDER_16, AgeBand.AGE_16_17):
        assert must_mask(_person(band))


def test_the_mask_is_padded_and_clipped_to_the_picture() -> None:
    box = Box(t_s=0, x=0.4, y=0.4, w=0.2, h=0.2)
    left, top, right, bottom = mask_rect(box, 200, 100)
    assert (left, top, right, bottom) == pytest.approx((70.0, 35.0, 130.0, 65.0)) and FACE_MASK_PAD == 0.25
    assert mask_rect(Box(t_s=0, x=0.0, y=0.9, w=0.2, h=0.1), 200, 100)[0] == 0.0
    assert mask_rect(Box(t_s=0, x=0.9, y=0.0, w=0.1, h=0.1), 200, 100)[2] == 200.0


def test_unconfirmed_faces_are_blacked_out_in_a_copy_and_adults_are_not(tmp_path: Path) -> None:
    frames = _frames(tmp_path / "f")
    child = _person(AgeBand.UNDER_16, Box(t_s=2.0, x=0.4, y=0.4, w=0.2, h=0.2), track="kid")
    adult = _person(AgeBand.ADULT, Box(t_s=4.0, x=0.4, y=0.4, w=0.2, h=0.2), track="adult")
    original = Path(frames[1].path).read_bytes()
    result = mask_frames(frames, [child, adult], tmp_path / "masked")
    assert [f.timestamp_s for f in result.frames] == [0.0, 2.0, 4.0] and [f.index for f in result.frames] == [0, 1, 2]
    assert result.frames[0].path == frames[0].path and result.frames[2].path == frames[2].path  # nothing to cover
    assert result.frames[1].path != frames[1].path and Path(result.frames[1].path).parent == tmp_path / "masked"
    assert _is_black(result.frames[1].path, 0.5, 0.5) and not _is_black(result.frames[1].path, 0.1, 0.1)
    assert result.areas_covered == 1 and result.masked_indices == frozenset({1})
    assert Path(frames[1].path).read_bytes() == original  # the original is never modified


def test_several_faces_in_one_frame_are_all_covered(tmp_path: Path) -> None:
    frames = _frames(tmp_path / "f", times=(0.0,))
    people = [_person(AgeBand.UNKNOWN, Box(t_s=0.0, x=0.05, y=0.4, w=0.1, h=0.2), track="a"),
              _person(AgeBand.UNKNOWN, Box(t_s=0.0, x=0.8, y=0.4, w=0.1, h=0.2), track="b")]
    result = mask_frames(frames, people, tmp_path / "m")
    assert _is_black(result.frames[0].path, 0.10, 0.5) and _is_black(result.frames[0].path, 0.85, 0.5)
    assert result.areas_covered == 2 and not (tmp_path / "m" / "missing").exists()


def test_nothing_is_written_when_there_is_nothing_to_cover(tmp_path: Path) -> None:
    frames = _frames(tmp_path / "f")
    result = mask_frames(frames, [_person(AgeBand.ADULT, Box(t_s=0.0, x=0.4, y=0.4, w=0.2, h=0.2))], tmp_path / "m")
    assert result.frames == frames and result.areas_covered == 0 and not (tmp_path / "m").exists()


def test_a_possible_face_is_covered_whoever_it_belongs_to(tmp_path: Path) -> None:
    frames = _frames(tmp_path / "f")
    unsure = Box(t_s=frames[1].timestamp_s, x=0.4, y=0.4, w=0.2, h=0.2)
    result = mask_frames(frames, [], tmp_path / "m", [unsure])
    assert result.masked_indices == {frames[1].index} and result.areas_covered == 1
    assert _is_black(result.frames[1].path, 0.5, 0.5) and not _is_black(result.frames[1].path, 0.1, 0.1)


def test_everyone_covers_adults_and_faces_the_finder_sees_for_itself(tmp_path: Path) -> None:
    frames = _frames(tmp_path / "f")
    adult = _person(AgeBand.ADULT, Box(t_s=frames[1].timestamp_s, x=0.05, y=0.4, w=0.1, h=0.2), track="adult")
    seen: list[tuple[int, ...]] = []

    def find(picture):
        seen.append(picture.shape)
        height, width = picture.shape[:2]
        return [[0.7 * width, 0.4 * height, 0.1 * width, 0.2 * height, 0.9]] if len(seen) == 3 else []

    result = mask_frames(frames, [adult], tmp_path / "m", everyone=True, find=find)
    assert len(seen) == 3  # every picture is looked at
    assert result.frames[0].path == frames[0].path  # nothing there
    assert _is_black(result.frames[1].path, 0.10, 0.5) and not _is_black(result.frames[1].path, 0.75, 0.5)
    assert _is_black(result.frames[2].path, 0.75, 0.5) and not _is_black(result.frames[2].path, 0.10, 0.5)
    assert result.areas_covered == 2 and result.masked_indices == {frames[1].index, frames[2].index}
    assert mask_frames(frames, [adult], tmp_path / "n").frames == frames  # an adult is otherwise left as they are
