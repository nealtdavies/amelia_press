"""Upload checks: programme length, bitrate tick/warning, the quote, and the upload endpoint."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from release_me.api import create_app
from release_me.billing import quote_pence, rate_text, scan_price_pence
from release_me.config import Settings
from release_me.intake import IntakeError, assess_quality, check_duration
from release_me.models import MediaInfo, QualityStatus

THREE_HOURS = 180 * 60


def _info(duration_s=2700.0, bitrate_bps=None) -> MediaInfo:
    return MediaInfo(duration_s=duration_s, has_audio=True, bitrate_bps=bitrate_bps)


# ---- duration

def test_a_programme_up_to_three_hours_is_accepted() -> None:
    check_duration(_info(THREE_HOURS), THREE_HOURS)
    check_duration(_info(1.0), THREE_HOURS)


def test_over_three_hours_is_refused_with_both_lengths_in_the_message() -> None:
    with pytest.raises(IntakeError, match=r"3:00:01 long; the maximum is 3:00:00"):
        check_duration(_info(THREE_HOURS + 1), THREE_HOURS)


@pytest.mark.parametrize("duration", [0.0, -1.0])
def test_an_unreadable_length_is_refused_because_it_cannot_be_priced(duration) -> None:
    with pytest.raises(IntakeError, match="cannot be priced"):
        check_duration(_info(duration), THREE_HOURS)


# ---- quality tick / warning

@pytest.mark.parametrize(("bps", "status"), [
    (10_000_000, QualityStatus.OK),   # the recommended rate
    (8_000_000, QualityStatus.OK),    # exactly the minimum ticks
    (7_990_000, QualityStatus.LOW),   # just under warns
    (25_000_000, QualityStatus.OK),   # above the recommended rate is fine
    (500_000, QualityStatus.LOW),
])
def test_bitrate_thresholds(bps, status) -> None:
    check = assess_quality(_info(bitrate_bps=bps), file_bytes=1, minimum_mbps=8, recommended_mbps=10)
    assert check.status is status and check.mbps == round(bps / 1e6, 2)


def test_messages_name_the_minimum_and_the_recommendation() -> None:
    ok = assess_quality(_info(bitrate_bps=9_000_000), 1, 8, 10)
    low = assess_quality(_info(bitrate_bps=3_000_000), 1, 8, 10)
    assert "9 Mbps meets the 8 Mbps minimum (10 Mbps recommended)" in ok.message
    assert "3 Mbps is below the 8 Mbps minimum (10 Mbps recommended)" in low.message
    assert "You can still continue" in low.message


def test_without_a_declared_bitrate_it_falls_back_to_size_over_duration() -> None:
    # 1.125 GB over 15 minutes is exactly 10 Mbps.
    check = assess_quality(_info(900.0), file_bytes=1_125_000_000, minimum_mbps=8, recommended_mbps=10)
    assert check.status is QualityStatus.OK and check.mbps == 10.0


def test_a_bitrate_that_cannot_be_measured_is_unknown_not_a_failure() -> None:
    check = assess_quality(_info(0.0), file_bytes=0, minimum_mbps=8, recommended_mbps=10)
    assert check.status is QualityStatus.UNKNOWN and check.mbps is None


# ---- quote: 50p a minute, by the started minute

@pytest.mark.parametrize(("seconds", "pence"), [
    (1, 50), (60, 50), (61, 100), (45 * 60, 2250), (45 * 60 + 1, 2300), (THREE_HOURS, 9000),
])
def test_quote_is_per_started_minute(seconds, pence) -> None:
    assert quote_pence(seconds, 50, 1) == pence


def test_the_price_and_its_length_are_settings_not_assumptions() -> None:
    assert quote_pence(45 * 60, 500, 15) == 1500 and quote_pence(30 * 60, 3000, 60) == 1500
    assert quote_pence(44 * 60, 2500, 45) == 2445  # part of a block is charged in proportion, up to the penny


@pytest.mark.parametrize(("pence", "minutes", "currency", "words"), [
    (50, 1, "gbp", "50p a minute"), (100, 1, "gbp", "£1 a minute"), (150, 1, "gbp", "£1.50 a minute"),
    (2500, 45, "gbp", "£25 for every 45 minutes"), (50, 1, "usd", "0.50 USD a minute"),
])
def test_a_rate_is_written_as_people_say_it(pence, minutes, currency, words) -> None:
    assert rate_text(pence, minutes, currency) == words


def test_fact_checking_makes_it_75_pence_a_minute() -> None:
    s = Settings.from_env()
    assert (scan_price_pence(s, 45 * 60, False), scan_price_pence(s, 45 * 60, True)) == (2250, 3375)
    assert scan_price_pence(s, 61, True) == 150  # two started minutes at 75p


def test_defaults_are_the_agreed_product_settings() -> None:
    s = Settings.from_env()
    assert (s.price_pence, s.price_minutes, s.fact_price_pence) == (50, 1, 25)
    assert (s.min_bitrate_mbps, s.recommended_bitrate_mbps) == (8, 10)
    assert s.max_duration_s == THREE_HOURS
    # 3 hours at the recommended 10 Mbps is 13.5 GB, so the size cap must leave room for it.
    assert s.max_upload_bytes >= THREE_HOURS * 10_000_000 / 8


# ---- upload endpoint

def _client(tmp_path: Path, **overrides) -> TestClient:
    settings = Settings.from_env()
    return TestClient(create_app(Settings(**{**settings.__dict__, "data_dir": tmp_path, **overrides})))


def _post(client: TestClient, video: Path):
    with video.open("rb") as v:
        return client.post("/api/jobs", data={"title": "T"}, files={"video": ("show.mp4", v, "video/mp4")})


def test_a_high_bitrate_upload_gets_the_tick(tmp_path: Path, hq_video: Path) -> None:
    resp = _post(_client(tmp_path), hq_video)
    assert resp.status_code == 201, resp.text
    quality = resp.json()["quality"]
    assert quality["status"] == "ok" and quality["mbps"] > 10 and "meets" in quality["message"]


def test_a_low_bitrate_upload_is_warned_but_accepted(tmp_path: Path, sample_video: Path) -> None:
    resp = _post(_client(tmp_path), sample_video)
    assert resp.status_code == 201
    assert resp.json()["quality"]["status"] == "low"


def test_too_long_is_refused_and_leaves_nothing_behind(tmp_path: Path, sample_video: Path) -> None:
    resp = _post(_client(tmp_path, max_duration_s=5.0), sample_video)  # the sample is 6 s
    assert resp.status_code == 422 and "maximum is 0:00:05" in resp.json()["detail"]
    assert not list((tmp_path / "jobs").iterdir())


def test_the_upload_page_states_the_rules(tmp_path: Path) -> None:
    client = _client(tmp_path)
    project = client.post("/projects", data={"name": "Series 1"}).url.path
    page = client.post(f"{project}/episodes", data={"title": "Episode 1"}).text
    assert "Up to 3 hours" in page and "10 Mbps is recommended" in page
