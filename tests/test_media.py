from pathlib import Path

import pytest

from release_me import media


def test_probe(sample_video: Path) -> None:
    info = media.probe(sample_video)
    assert info.duration_s == pytest.approx(6.0, abs=0.1)
    assert (info.width, info.height) == (320, 240)
    assert info.has_audio


def test_extract_frames_catches_cut_and_periodic_floor(sample_video: Path, tmp_path: Path) -> None:
    frames = media.extract_frames(sample_video, tmp_path / "f", scene_threshold=0.4, max_gap_s=2.0)
    ts = [round(f.timestamp_s, 1) for f in frames]
    assert ts[0] == 0.0
    assert 3.0 in ts  # hard cut detected
    assert all(b - a <= 2.0 + 1e-6 for a, b in zip(ts, ts[1:], strict=False))  # periodic floor honoured
    assert all(Path(f.path).is_file() for f in frames)


def test_extract_audio(sample_video: Path, tmp_path: Path) -> None:
    wav = media.extract_audio(sample_video, tmp_path / "a.wav")
    assert wav.read_bytes()[:4] == b"RIFF"


def test_probe_rejects_non_video(tmp_path: Path) -> None:
    bogus = tmp_path / "x.mp4"
    bogus.write_text("not a video")
    with pytest.raises(media.MediaError):
        media.probe(bogus)
