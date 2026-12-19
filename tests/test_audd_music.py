"""AudD adapter, tested against AudD's own SDK models (not a copy of them)."""

from pathlib import Path

import pytest

audd_models = pytest.importorskip("audd.models")
audd = pytest.importorskip("audd")

from release_me.music import CATALOG_CUSTOM, CATALOG_PUBLIC, MusicServiceError  # noqa: E402
from release_me.providers.audd_music import AuddRecogniser  # noqa: E402


class FakeClient:
    def __init__(self, result=None, error: Exception | None = None) -> None:
        self.result, self.error, self.calls = result or [], error, []

    def recognize_enterprise(self, source, **kwargs):
        self.calls.append((source, kwargs))
        if self.error:
            raise self.error
        return self.result


def recogniser(client, **kw) -> AuddRecogniser:
    return AuddRecogniser(client, (audd.AudDError,), **kw)


def test_public_match_maps_every_documented_field(tmp_path: Path) -> None:
    sdk = audd_models.EnterpriseMatch(
        score=87, timecode="01:04", artist="Artist", title="Song", album="Album", label="Label",
        release_date="2020-01-01", isrc="GBABC2000001", upc="123456789012",
        start_seconds=64.2, end_seconds=71.8)
    client = FakeClient([sdk])
    [match] = recogniser(client).identify(tmp_path / "a.wav")
    assert (match.title, match.artist, match.album, match.label) == ("Song", "Artist", "Album", "Label")
    assert (match.isrc, match.upc) == ("GBABC2000001", "123456789012")
    assert (match.start_s, match.end_s) == (64.2, 71.8)
    assert (match.score, match.confidence) == (87.0, 0.87)
    assert match.catalog == CATALOG_PUBLIC and match.custom_id is None
    assert match.composers == () and match.publishers == ()   # AudD returns neither
    assert client.calls == [(tmp_path / "a.wav", {})]


def test_custom_catalogue_match_is_flagged() -> None:
    [match] = recogniser(FakeClient([audd_models.EnterpriseMatch(audio_id=42, start_seconds=0, end_seconds=12)])
                         ).identify(Path("a.wav"))
    assert match.catalog == CATALOG_CUSTOM and match.custom_id == 42 and match.identified


def test_missing_score_means_no_confidence_not_zero() -> None:
    [match] = recogniser(FakeClient([audd_models.EnterpriseMatch(artist="A", title="T")])).identify(Path("a.wav"))
    assert match.score is None and match.confidence is None


def test_out_of_range_score_is_clamped() -> None:
    [match] = recogniser(FakeClient([audd_models.EnterpriseMatch(artist="A", score=250)])).identify(Path("a.wav"))
    assert match.confidence == 1.0


def test_limit_is_passed_through_only_when_set() -> None:
    client = FakeClient()
    recogniser(client, limit=10).identify(Path("a.wav"))
    assert client.calls[0][1] == {"limit": 10}


def test_service_errors_become_music_service_errors() -> None:
    err = audd.AudDConnectionError("timed out", original=OSError("x"))
    with pytest.raises(MusicServiceError, match="AudD: timed out"):
        recogniser(FakeClient(error=err)).identify(Path("a.wav"))


def test_unexpected_errors_are_not_swallowed() -> None:
    with pytest.raises(KeyError):
        recogniser(FakeClient(error=KeyError("bug"))).identify(Path("a.wav"))


def test_from_env_builds_a_real_client_without_making_a_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUDD_API_TOKEN", "test-token-not-real")
    assert AuddRecogniser.from_env().vendor == "audd"


def test_real_sdk_end_to_end_with_only_the_network_replaced(tmp_path: Path) -> None:
    """Real AudD client -> request on the wire -> reply parsed by the SDK -> our cues.

    The reply body is built from the shapes in the SDK's own models (a list of chunks,
    each with ``offset`` and ``songs``); it is not a recording of a real response.
    """
    import httpx

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        song = {"artist": "Library", "title": "Cue One", "score": 90, "isrc": "GBABC2000001",
                "start_offset": 2000, "end_offset": 12000}
        return httpx.Response(200, json={"status": "success", "result": [
            {"offset": "00:00", "songs": [song]},
            {"offset": "00:12", "songs": [{**song, "start_offset": 0, "end_offset": 12000}]},
            {"offset": "01:00", "songs": []},
        ]})

    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF....WAVE")
    client = audd.AudD("test-token-not-real", httpx_client=httpx.Client(transport=httpx.MockTransport(handler)))
    matches = AuddRecogniser(client, (audd.AudDError,)).identify(clip)

    assert str(seen[0].url) == "https://enterprise.audd.io/"
    body = seen[0].read()
    assert b'name="api_token"' in body and b'filename="clip.wav"' in body
    assert str(tmp_path).encode() not in body          # only the base name leaves the machine
    assert [(m.start_s, m.end_s) for m in matches] == [(2.0, 12.0), (12.0, 24.0)]

    from release_me.music import merge_cues
    [cue] = merge_cues(matches)
    assert (cue.title, cue.isrc, cue.start_s, cue.end_s, cue.confidence) == ("Cue One", "GBABC2000001", 2.0, 24.0, 0.9)
