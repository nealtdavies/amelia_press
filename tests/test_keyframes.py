from pathlib import Path

from PIL import Image, ImageDraw

from release_me.keyframes import dhash, evenly_sample, hamming, unique_frames
from release_me.models import Frame


def _frame(tmp: Path, i: int, box_left: int) -> Frame:
    """Navy frame with a white box; moving the box changes horizontal structure."""
    img = Image.new("RGB", (160, 90), "navy")
    ImageDraw.Draw(img).rectangle((box_left, 10, box_left + 50, 80), fill="white")
    path = tmp / f"f{i}.jpg"
    img.save(path)
    return Frame(index=i, timestamp_s=float(i), path=str(path))


def test_identical_frames_hash_equal(tmp_path: Path) -> None:
    a, b = _frame(tmp_path, 0, 10), _frame(tmp_path, 1, 10)
    assert hamming(dhash(a.path), dhash(b.path)) == 0


def test_unique_frames_drops_repeats_keeps_changes(tmp_path: Path) -> None:
    frames = [_frame(tmp_path, 0, 10), _frame(tmp_path, 1, 10),   # repeat
              _frame(tmp_path, 2, 55), _frame(tmp_path, 3, 100),  # box moves: new shots
              _frame(tmp_path, 4, 10)]                            # back to first shot
    assert hamming(dhash(frames[0].path), dhash(frames[3].path)) > 24
    kept = [f.index for f in unique_frames(frames)]
    assert kept == [0, 2, 3]


def test_evenly_sample(tmp_path: Path) -> None:
    frames = [Frame(index=i, timestamp_s=i, path="x") for i in range(10)]
    assert [f.index for f in evenly_sample(frames, 5)] == [0, 2, 4, 6, 8]
    assert evenly_sample(frames, 0) == []
    assert len(evenly_sample(frames, 50)) == 10


def test_coverage_floor_keeps_similar_frames_periodically(tmp_path: Path) -> None:
    base = _frame(tmp_path, 0, 10)
    frames = [Frame(index=i, timestamp_s=i * 2.0, path=base.path) for i in range(16)]  # 30 s
    kept = [f.timestamp_s for f in unique_frames(frames, coverage_interval_s=10.0)]
    assert kept == [0.0, 10.0, 20.0, 30.0]
