from __future__ import annotations

import os
import subprocess
import tempfile
import uuid
from pathlib import Path

import pytest

# Isolate the module-level app's data directory before any import of release_me.api.
os.environ.setdefault("RELEASE_ME_DATA_DIR", tempfile.mkdtemp(prefix="release-me-test-"))
# Tests that are not about signing in or the free test run as one local developer who pays for everything.
os.environ["RELEASE_ME_AUTH_MODE"] = "dev"
os.environ["RELEASE_ME_FREE_TEST_MINUTES"] = "0"

ROOT = Path(__file__).resolve().parent.parent

# The whole suite can be run on Firestore instead of SQLite, against its emulator:
#   FIRESTORE_EMULATOR_HOST=127.0.0.1:8089 RELEASE_ME_TEST_FIRESTORE=1 pytest
# Each data folder is given an empty database of its own, as with SQLite.
if os.environ.get("RELEASE_ME_TEST_FIRESTORE"):
    if not os.environ.get("FIRESTORE_EMULATOR_HOST"):
        raise RuntimeError("RELEASE_ME_TEST_FIRESTORE needs the emulator: set FIRESTORE_EMULATOR_HOST")
    from release_me import db
    from release_me.firestore_db import FirestoreDatabase

    _RUN = uuid.uuid4().hex[:8]

    def _emulated(data_dir: Path) -> FirestoreDatabase:
        return FirestoreDatabase(f"t-{_RUN}-{db.key_of(str(Path(data_dir).resolve()))[:12]}", "(default)")

    db.SqliteDatabase = _emulated  # before anything imports it by name


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """6 s clip: 3 s test pattern then 3 s solid red (one hard cut), with a sine tone."""
    out = tmp_path_factory.mktemp("media") / "sample.mp4"
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=3",
            "-f", "lavfi", "-i", "color=c=red:size=320x240:rate=25:duration=3",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
            "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map", "[v]", "-map", "2:a", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(out),
        ],
        check=True,
    )
    return out


@pytest.fixture(scope="session")
def hq_video(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """3 s of noisy 720p at about 11 Mbps (constant bitrate): passes the 8 Mbps quality minimum."""
    out = tmp_path_factory.mktemp("media") / "hq.mp4"
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25:duration=3,noise=alls=100:allf=t",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
            "-c:v", "libx264", "-b:v", "10M", "-minrate", "10M", "-maxrate", "10M", "-bufsize", "10M",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(out),
        ],
        check=True,
    )
    return out


@pytest.fixture()
def sample_releases() -> Path:
    return ROOT / "examples" / "releases_sample.csv"


@pytest.fixture(autouse=True)
def google_calls_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """One Google call at a time, so scripted replies are used in the order they are written."""
    from release_me.providers import google_api

    monkeypatch.setattr(google_api, "PARALLEL_CALLS", 1)
