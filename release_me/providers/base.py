"""Provider contracts. Each analysis capability is a swappable adapter.

Candidate production adapters (verified against vendor docs, see
docs/ARCHITECTURE.md §4) — none are implemented in v0.1:

* Faces: AWS Rekognition StartFaceSearch (match against a per-job collection
  built from release headshots) and StartCelebrityRecognition (public figures).
* Logos: Google Video Intelligence LOGO_RECOGNITION; Vision API LOGO_DETECTION.
* Artwork / archive provenance: Google Vision WEB_DETECTION (matching pages).
* Locations: Google Vision LANDMARK_DETECTION + transcript cues.
* Music: ACRCloud identification (commercial + production-library catalogues).

Privacy rule enforced by contract: providers must NOT attempt open-web
identification of private individuals. Names for non-public people come only
from production documents, on-screen captions or the programme's own audio.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from ..models import DetectedItem, Frame, PersonCandidate, ReleaseRecord


@runtime_checkable
class FaceProvider(Protocol):
    name: str

    def analyse(
        self,
        frames: list[Frame],
        references: list[ReleaseRecord],
        allow_public_figures: bool,
    ) -> list[PersonCandidate]: ...


@runtime_checkable
class VisualItemProvider(Protocol):
    """Logos, artwork/archive and locations from sampled frames."""

    name: str

    def analyse(self, frames: list[Frame]) -> list[DetectedItem]: ...


@runtime_checkable
class AudioProvider(Protocol):
    """Music identification and audio-derived location cues."""

    name: str

    def analyse(self, audio_path: Path | None, duration_s: float) -> list[DetectedItem]: ...


class ProviderSet:
    """The bundle of adapters a pipeline run uses."""

    def __init__(
        self,
        name: str,
        faces: FaceProvider,
        visual: list[VisualItemProvider],
        audio: list[AudioProvider],
    ) -> None:
        self.name = name
        self.faces = faces
        self.visual = visual
        self.audio = audio
