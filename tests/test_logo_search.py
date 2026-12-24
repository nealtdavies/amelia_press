"""The second pass for named logos, on drawn pictures: found again, not invented, and graphics left alone."""

from pathlib import Path

import pytest

from release_me.logo_search import MAX_EXAMPLES, MAX_EXAMPLES_ALL, MIN_EXAMPLES, LogoSearch, _shares
from release_me.models import Box, DetectedItem, FindingType, Frame, TimeRange
from release_me.pipeline import run_pipeline
from release_me.providers import get_provider_set
from release_me.releases import parse_releases

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

WIDTH, HEIGHT = 640, 360
LOGO_AT = (60, 50)


def _logo(seed: int = 1, name: str = "Kestrel") -> "np.ndarray":
    """A detailed mark: scattered shapes and lettering, so it has features to match."""
    rng = np.random.default_rng(seed)
    logo = np.full((100, 240, 3), 30, np.uint8)
    for _ in range(40):
        centre = (int(rng.integers(8, 232)), int(rng.integers(8, 92)))
        cv2.circle(logo, centre, int(rng.integers(3, 12)), [int(v) for v in rng.integers(60, 255, 3)], -1)
    cv2.putText(logo, name, (20, 68), cv2.FONT_HERSHEY_SCRIPT_COMPLEX, 1.8, (255, 255, 255), 2)
    return logo


def _picture(seed: int, level: int) -> "np.ndarray":
    """A background of its own: ``level`` sets how light it is, so two pictures can be plainly different."""
    rng = np.random.default_rng(seed)
    noise = rng.integers(-25, 25, (HEIGHT, WIDTH, 1))
    return np.clip(level + noise, 0, 255).astype(np.uint8).repeat(3, axis=2)


def _paste(picture: "np.ndarray", logo: "np.ndarray", at: tuple[int, int], scale: float = 1.0) -> "np.ndarray":
    out = picture.copy()
    mark = cv2.resize(logo, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    x, y = at
    out[y:y + mark.shape[0], x:x + mark.shape[1]] = mark
    return out


def _frames(tmp_path: Path, pictures: list) -> list[Frame]:
    """One sampled frame a second, so each is its own camera shot."""
    frames = []
    for i, picture in enumerate(pictures):
        path = tmp_path / f"{i}.png"
        cv2.imwrite(str(path), picture)
        frames.append(Frame(index=i, timestamp_s=float(i), path=str(path)))
    return frames


def _found_at_start(logo: "np.ndarray") -> DetectedItem:
    """What the logo service reported: the brand, once, in the first frame."""
    h, w = logo.shape[:2]
    box = Box(t_s=0.0, x=LOGO_AT[0] / WIDTH, y=LOGO_AT[1] / HEIGHT, w=w / WIDTH, h=h / HEIGHT)
    return DetectedItem(label="Kestrel", finding_type=FindingType.LOGO, confidence=0.9,
                        appearances=[TimeRange(start_s=0.0, end_s=0.0)], boxes=[box],
                        max_frame_share=round(w * h / (WIDTH * HEIGHT), 4))


def test_a_logo_is_found_again_in_a_shot_the_service_missed(tmp_path: Path) -> None:
    logo = _logo()
    frames = _frames(tmp_path, [_paste(_picture(1, 100), logo, LOGO_AT), _picture(2, 160),
                                _paste(_picture(3, 60), logo, (330, 210), 0.8)])
    brand = _found_at_start(logo)

    assert LogoSearch().analyse([brand], frames) == 1

    added = [b for b in brand.boxes if b.t_s == 2.0]
    assert len(added) == 1
    assert added[0].x == pytest.approx(330 / WIDTH, abs=0.02) and added[0].y == pytest.approx(210 / HEIGHT, abs=0.02)
    assert added[0].w == pytest.approx(192 / WIDTH, abs=0.03) and added[0].h == pytest.approx(80 / HEIGHT, abs=0.03)
    assert [(a.start_s, a.end_s) for a in brand.appearances] == [(0.0, 0.0), (2.0, 2.0)]
    assert [b.t_s for b in brand.boxes] == [0.0, 2.0]  # nothing in the shot without the logo
    assert brand.evidence[-1].kind == "logo_match" and "1 more camera shot" in brand.evidence[-1].detail


def test_another_brands_mark_is_not_counted(tmp_path: Path) -> None:
    logo = _logo()
    other = _paste(_picture(2, 160), _logo(7, "Umbro"), LOGO_AT)
    frames = _frames(tmp_path, [_paste(_picture(1, 100), logo, LOGO_AT), other])
    brand = _found_at_start(logo)
    assert LogoSearch().analyse([brand], frames) == 0
    assert len(brand.boxes) == 1 and not brand.evidence


def test_a_shot_already_counted_is_not_searched(tmp_path: Path) -> None:
    logo = _logo()
    frames = _frames(tmp_path, [_paste(_picture(1, 100), logo, LOGO_AT), _paste(_picture(3, 60), logo, (330, 210))])
    brand = _found_at_start(logo)
    brand.appearances.append(TimeRange(start_s=1.0, end_s=1.0))  # its name was read there
    assert LogoSearch().analyse([brand], frames) == 0
    assert len(brand.boxes) == 1


def test_a_graphic_laid_over_different_pictures_is_not_searched_for(tmp_path: Path) -> None:
    logo = _logo()
    frames = _frames(tmp_path, [_paste(_picture(i, level), logo, LOGO_AT)
                                for i, level in enumerate((20, 80, 150, 220))])
    brand = _found_at_start(logo)
    assert LogoSearch().analyse([brand], frames) == 0
    assert len(brand.boxes) == 1


def test_a_sign_filmed_by_the_same_camera_setup_again_is_counted(tmp_path: Path) -> None:
    logo = _logo()
    frames = _frames(tmp_path, [_paste(_picture(i, 100), logo, LOGO_AT) for i in range(4)])
    brand = _found_at_start(logo)
    assert LogoSearch().analyse([brand], frames) == 3
    assert [b.t_s for b in brand.boxes] == [0.0, 1.0, 2.0, 3.0]


def test_a_plain_shape_has_too_little_detail_to_search_for(tmp_path: Path) -> None:
    flat = np.full((100, 240, 3), 30, np.uint8)
    frames = _frames(tmp_path, [_paste(_picture(1, 100), flat, LOGO_AT), _paste(_picture(2, 160), flat, LOGO_AT)])
    assert LogoSearch().analyse([_found_at_start(flat)], frames) == 0


def test_with_nothing_to_search_for_nothing_happens(tmp_path: Path) -> None:
    assert LogoSearch().analyse([], _frames(tmp_path, [_picture(1, 100)])) == 0
    assert LogoSearch().analyse([_found_at_start(_logo())], []) == 0


def test_brands_found_rarely_leave_their_share_of_examples_to_the_others() -> None:
    assert _shares([500]) == [MAX_EXAMPLES]
    assert _shares([300, 1, 2, 1]) == [MAX_EXAMPLES, 1, 2, 1]
    crowded = _shares([100] * 30)
    assert set(crowded) == {MIN_EXAMPLES}  # many busy brands: each still has a usable number
    assert sum(_shares([100] * 8)) == MAX_EXAMPLES_ALL


class _Recorder(LogoSearch):
    def __init__(self) -> None:
        super().__init__()
        self.asked: list[str] = []

    def analyse(self, brands, frames) -> int:
        self.asked = [b.label for b in brands]
        return 0


def test_only_named_brands_that_are_not_the_channels_own_are_searched_for(
        sample_video: Path, sample_releases: Path, tmp_path: Path) -> None:
    def run(own_brands: tuple[str, ...]) -> list[str]:
        providers = get_provider_set("mock")
        providers.logo_search = recorder = _Recorder()
        run_pipeline(job_id="test", title="T", video=sample_video, work_dir=tmp_path,
                     releases=parse_releases(sample_releases), providers=providers,
                     scene_threshold=0.4, allow_public_figures=False, budget_usd=6.0, own_brands=own_brands)
        return recorder.asked

    named = run(())
    assert named
    assert run((named[0],)) == named[1:]
