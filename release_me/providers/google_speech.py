"""Google Cloud Speech-to-Text adapter (v1 ``speech:recognize``, synchronous).

Facts used here were read from live replies, not assumed (``tests/fixtures/speech_*.json``):

* ``POST https://speech.googleapis.com/v1/speech:recognize`` with ``{"config": {...}, "audio":
  {"content": <base64 audio>}}`` returns ``{"results": [{"alternatives": [{"transcript",
  "confidence", "words": [{"startTime": "1.200s", "endTime": "1.700s", "word"}]}]}]}``.
  Word times are strings in seconds with a trailing ``s`` and need ``enableWordTimeOffsets``.
* Audio with nothing to transcribe comes back as ``{}``; that is still a success and is billed.
* The synchronous call takes at most one minute of audio. Programmes are cut into chunks
  shorter than that, each cut placed in the quietest moment near the end of the chunk so
  that words are not split. Chunks that are silent are not sent.

Billing (cloud.google.com/speech-to-text/pricing, v1 standard, **without data logging**) is per
second of audio sent. Data logging is opt-in and is never enabled here.
"""

from __future__ import annotations

import base64
import wave
from pathlib import Path
from typing import Any

import numpy as np

from ..models import TranscriptSegment
from .google_api import GoogleApiClient, GoogleApiError

# The EU address: Google keeps the audio within Europe (https://docs.cloud.google.com/speech-to-text/docs/v1/endpoints).
SPEECH_URL = "https://eu-speech.googleapis.com/v1/speech:recognize"
LANGUAGE_ENV = "RELEASE_ME_SPEECH_LANGUAGE"
DEFAULT_LANGUAGE = "en-GB"  # UK productions; override per deployment
MAX_CHUNK_S = 55.0  # under the one-minute synchronous limit
CUT_SEARCH_S = 6.0  # look for a quiet moment in the last few seconds of a chunk
CUT_WINDOW_S = 0.2
SILENCE_RMS = 20.0  # int16 units; below this a chunk is treated as silence and not sent


def _quietest_cut(samples: np.ndarray, rate: int, start: int, ideal_end: int) -> int:
    """Sample index of the quietest moment in the last CUT_SEARCH_S before ``ideal_end``."""
    window = max(1, int(CUT_WINDOW_S * rate))
    lo = max(start + window, ideal_end - int(CUT_SEARCH_S * rate))
    best, best_energy = ideal_end, None
    for at in range(lo, ideal_end - window + 1, window):
        energy = float(np.mean(np.abs(samples[at:at + window].astype(np.int32))))
        if best_energy is None or energy < best_energy:
            best, best_energy = at + window // 2, energy
    return best


def split_chunks(samples: np.ndarray, rate: int, max_chunk_s: float = MAX_CHUNK_S) -> list[tuple[int, int]]:
    """(start, end) sample ranges, each at most ``max_chunk_s`` long, cut at quiet moments."""
    limit = int(max_chunk_s * rate)
    chunks, start = [], 0
    while start < len(samples):
        if len(samples) - start <= limit:
            chunks.append((start, len(samples)))
            break
        cut = _quietest_cut(samples, rate, start, start + limit)
        chunks.append((start, cut))
        start = cut
    return chunks


def _seconds(value: str) -> float:
    return float(value.rstrip("s"))


def parse_results(reply: dict[str, Any], offset_s: float, chunk_end_s: float) -> list[TranscriptSegment]:
    segments = []
    for result in reply.get("results", []):
        alternatives = result.get("alternatives") or []
        if not alternatives or not alternatives[0].get("transcript", "").strip():
            continue
        best = alternatives[0]
        words = best.get("words") or []
        start = offset_s + _seconds(words[0]["startTime"]) if words else offset_s
        end = offset_s + _seconds(words[-1]["endTime"]) if words else chunk_end_s
        segments.append(TranscriptSegment(start_s=round(start, 3), end_s=round(max(end, start), 3),
                                          text=best["transcript"].strip()))
    return segments


class GoogleSpeechProvider:
    name = "google-speech"
    sends_images = False

    def __init__(self, client: GoogleApiClient, language: str = DEFAULT_LANGUAGE) -> None:
        self._client = client
        self._language = language
        self.notices: list[str] = []

    def transcribe(self, audio_path: Path | None, duration_s: float) -> list[TranscriptSegment]:
        self.notices = []
        if audio_path is None:
            return []
        with wave.open(str(audio_path), "rb") as wav:
            if wav.getsampwidth() != 2 or wav.getnchannels() != 1:
                raise ValueError("Speech input must be 16-bit mono PCM (media.extract_audio makes it)")
            rate = wav.getframerate()
            samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
        segments: list[TranscriptSegment] = []
        failed = 0
        first_problem = ""
        chunks = split_chunks(samples, rate)
        spoken = [(start, end) for start, end in chunks
                  if float(np.sqrt(np.mean(samples[start:end].astype(np.float64) ** 2))) >= SILENCE_RMS]

        def payload(start: int, end: int) -> dict[str, Any]:
            return {"config": {"languageCode": self._language, "encoding": "LINEAR16",
                               "sampleRateHertz": rate, "audioChannelCount": 1,
                               "enableWordTimeOffsets": True, "enableAutomaticPunctuation": True},
                    "audio": {"content": base64.b64encode(samples[start:end].tobytes()).decode("ascii")}}

        replies = self._client.post_many(SPEECH_URL, (payload(start, end) for start, end in spoken))
        for (start, end), reply in zip(spoken, replies, strict=True):
            if isinstance(reply, GoogleApiError):
                failed += 1
                first_problem = first_problem or str(reply)
                continue
            segments += parse_results(reply, start / rate, end / rate)
        if failed:
            self.notices.append(f"Speech-to-text: {failed} of {len(chunks)} stretches of audio could not be "
                                f"transcribed ({first_problem}); spoken brands, names and facts in them were "
                                "NOT checked.")
        return segments
