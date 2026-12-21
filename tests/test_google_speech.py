"""Google Speech-to-Text adapter, tested on a reply recorded from the live service."""

import json
import wave
from pathlib import Path

import numpy as np
import pytest

from release_me.providers.google_api import GoogleApiClient
from release_me.providers.google_speech import (MAX_CHUNK_S, GoogleSpeechProvider, parse_results,
                                                split_chunks)

FIXTURES = Path(__file__).parent / "fixtures"
RATE = 16000


def _tone(seconds: float, amplitude: int = 3000) -> np.ndarray:
    t = np.arange(int(seconds * RATE))
    return (amplitude * np.sin(2 * np.pi * 440 * t / RATE)).astype("<i2")


def _wav(path: Path, samples: np.ndarray) -> Path:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(samples.tobytes())
    return path


# ---- chunking

def test_short_audio_is_one_chunk() -> None:
    assert split_chunks(_tone(30), RATE) == [(0, 30 * RATE)]


def test_long_audio_is_cut_in_the_quiet_moment_near_the_end_of_each_chunk() -> None:
    audio = _tone(130)
    quiet_start = int(52.0 * RATE)
    audio[quiet_start:quiet_start + int(0.6 * RATE)] = 0  # a pause at 52.0 to 52.6 s
    chunks = split_chunks(audio, RATE)
    assert chunks[0][0] == 0 and abs(chunks[0][1] / RATE - 52.3) < 0.2  # cut inside the pause
    assert all((end - start) / RATE <= MAX_CHUNK_S for start, end in chunks)
    assert [b[0] for b in chunks[1:]] == [a[1] for a in chunks[:-1]] and chunks[-1][1] == len(audio)  # no gaps


def test_three_hours_of_audio_is_chunked_without_gaps_or_overlaps() -> None:
    audio = np.zeros(3 * 3600 * 1000, dtype="<i2")  # 1 kHz is plenty to exercise the splitting
    chunks = split_chunks(audio, 1000)
    assert chunks[-1][1] == len(audio) and all(e > s for s, e in chunks)
    assert all((e - s) / 1000 <= MAX_CHUNK_S for s, e in chunks)


# ---- parsing the recorded reply

def test_the_recorded_reply_becomes_one_timed_segment() -> None:
    reply = json.loads((FIXTURES / "speech_brooklyn.json").read_text())
    [segment] = parse_results(reply, offset_s=0.0, chunk_end_s=3.0)
    assert (segment.start_s, segment.end_s, segment.text) == (0.0, 1.6, "how old is the Brooklyn Bridge")


def test_times_are_shifted_by_where_the_chunk_starts() -> None:
    reply = json.loads((FIXTURES / "speech_brooklyn.json").read_text())
    [segment] = parse_results(reply, offset_s=110.0, chunk_end_s=113.0)
    assert (segment.start_s, segment.end_s) == (110.0, 111.6)


def test_empty_and_blank_results_are_ignored() -> None:
    assert parse_results({}, 0.0, 1.0) == []
    assert parse_results({"results": [{"alternatives": [{"transcript": "  "}]}, {"alternatives": []}]}, 0.0, 1.0) == []


def test_without_word_times_the_segment_spans_its_chunk() -> None:
    reply = {"results": [{"alternatives": [{"transcript": "hello there"}]}]}
    [segment] = parse_results(reply, offset_s=5.0, chunk_end_s=9.0)
    assert (segment.start_s, segment.end_s) == (5.0, 9.0)


# ---- calling the service

class Recorder:
    def __init__(self, reply=None, status=200):
        self.reply, self.status, self.payloads = reply or {}, status, []

    def __call__(self, url, headers, body, timeout):
        self.payloads.append(json.loads(body))
        return self.status, json.dumps(self.reply).encode()


def _provider(transport):
    return GoogleSpeechProvider(GoogleApiClient("k", transport=transport, sleep=lambda s: None))


def test_the_request_asks_for_word_times_and_never_for_data_logging(tmp_path: Path) -> None:
    transport = Recorder(json.loads((FIXTURES / "speech_brooklyn.json").read_text()))
    segments = _provider(transport).transcribe(_wav(tmp_path / "a.wav", _tone(3)), 3.0)
    assert [s.text for s in segments] == ["how old is the Brooklyn Bridge"]
    [payload] = transport.payloads
    assert payload["config"] == {"languageCode": "en-GB", "encoding": "LINEAR16", "sampleRateHertz": 16000,
                                 "audioChannelCount": 1, "enableWordTimeOffsets": True,
                                 "enableAutomaticPunctuation": True}  # no logging or model-improvement field
    assert set(payload) == {"config", "audio"}


def test_the_language_is_configurable(tmp_path: Path) -> None:
    transport = Recorder()
    GoogleSpeechProvider(GoogleApiClient("k", transport=transport), language="en-US").transcribe(
        _wav(tmp_path / "a.wav", _tone(1)), 1.0)
    assert transport.payloads[0]["config"]["languageCode"] == "en-US"


def test_silent_stretches_are_not_sent_and_so_not_paid_for(tmp_path: Path) -> None:
    transport = Recorder()
    assert _provider(transport).transcribe(_wav(tmp_path / "s.wav", np.zeros(5 * RATE, dtype="<i2")), 5.0) == []
    assert transport.payloads == []


def test_each_chunk_is_a_separate_request_and_offsets_follow_the_chunk(tmp_path: Path) -> None:
    reply = json.loads((FIXTURES / "speech_brooklyn.json").read_text())
    transport = Recorder(reply)
    segments = _provider(transport).transcribe(_wav(tmp_path / "long.wav", _tone(120)), 120.0)
    assert len(transport.payloads) == len(segments) >= 3
    starts = [s.start_s for s in segments]
    assert starts == sorted(starts) and starts[0] == 0.0 and starts[1] > 40.0


def test_a_failed_chunk_is_reported_and_the_rest_is_kept(tmp_path: Path) -> None:
    reply = json.loads((FIXTURES / "speech_brooklyn.json").read_text())
    denied = b'{"error": {"status": "PERMISSION_DENIED", "message": "API disabled"}}'
    replies = iter([(200, json.dumps(reply).encode()), (403, denied)])
    provider = GoogleSpeechProvider(GoogleApiClient("k", transport=lambda *a: next(replies)))
    segments = provider.transcribe(_wav(tmp_path / "long.wav", _tone(80)), 80.0)
    assert len(segments) == 1
    assert provider.notices == ["Speech-to-text: 1 of 2 stretches of audio could not be transcribed "
                                "(Google returned HTTP 403 (PERMISSION_DENIED: API disabled)); spoken brands, "
                                "names and facts in them were NOT checked."]


def test_no_audio_means_no_transcript_and_no_request() -> None:
    transport = Recorder()
    assert _provider(transport).transcribe(None, 10.0) == [] and transport.payloads == []


def test_input_that_is_not_16_bit_mono_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "stereo.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(b"\0" * 4000)
    with pytest.raises(ValueError, match="16-bit mono"):
        _provider(Recorder()).transcribe(path, 1.0)
