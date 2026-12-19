"""Provider contracts. Each analysis capability is a swappable adapter.

Candidate production adapters (verified against vendor docs, see
docs/ARCHITECTURE.md §4). Per-minute video APIs are deliberately avoided
for cost (docs/COSTS.md):

* Faces: self-hosted OpenCV YuNet + SFace (``local_faces.py``) for detection,
  clustering and release-headshot matching; AWS Rekognition RecognizeCelebrities
  (image API, $0.001/image) once per unidentified person for public figures.
* Logos: Google Vision LOGO_DETECTION on de-duplicated keyframes.
* Artwork / archive provenance: Google Vision WEB_DETECTION (matching pages).
* Locations: Google Vision LANDMARK_DETECTION + transcript cues.
* On-screen text: Google Vision TEXT_DETECTION (school names, signs, plates).
* Speech: AWS Transcribe standard batch.
* Music: ACRCloud identification (commercial + production-library catalogues).

Privacy rule enforced by contract: providers must NOT attempt open-web
identification of private individuals. Names for non-public people come only
from production documents, on-screen captions or the programme's own audio.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from ..models import DetectedItem, Frame, PersonCandidate, ReleaseRecord, TranscriptSegment


@runtime_checkable
class FaceProvider(Protocol):
    """Faces are detected and clustered locally (free); public-figure lookup is
    a separate, paid, per-person step whose call count the budget planner sets."""

    name: str

    def analyse(self, frames: list[Frame], references: list[ReleaseRecord]) -> list[PersonCandidate]: ...

    def lookup_public_figures(self, people: list[PersonCandidate], limit: int) -> int:
        """Identify up to ``limit`` of ``people``; return the number of paid calls made."""
        ...


@runtime_checkable
class VisualItemProvider(Protocol):
    """Logos, artwork/archive and locations from de-duplicated keyframes.

    ``price_key`` names the per-image price in ``pricing.PRICES``; the pipeline
    passes at most the planner's allowance of frames for that key.
    """

    name: str
    price_key: str

    def analyse(self, frames: list[Frame]) -> list[DetectedItem]: ...


@runtime_checkable
class AudioProvider(Protocol):
    """Music identification. ``max_requests`` is the planner's paid-call allowance."""

    name: str

    def analyse(
        self, audio_path: Path | None, duration_s: float, max_requests: int
    ) -> list[DetectedItem]: ...


@runtime_checkable
class SpeechProvider(Protocol):
    """Speech-to-text with timings: spoken brand mentions (BRD-04/05), names (CHD-05)."""

    name: str

    def transcribe(self, audio_path: Path | None, duration_s: float) -> list[TranscriptSegment]: ...


class ProviderSet:
    """The bundle of adapters a pipeline run uses."""

    def __init__(
        self,
        name: str,
        faces: FaceProvider,
        visual: list[VisualItemProvider],
        audio: list[AudioProvider],
        speech: SpeechProvider,
    ) -> None:
        self.name = name
        self.faces = faces
        self.visual = visual
        self.audio = audio
        self.speech = speech
