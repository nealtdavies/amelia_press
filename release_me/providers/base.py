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
* On-screen text: Google Vision TEXT_DETECTION. Speech: Google Speech-to-Text v1.
* On-screen text: Google Vision TEXT_DETECTION (school names, signs, plates).
* Speech: Google Cloud Speech-to-Text v1 (``google_speech.py``), standard model, no data logging.
* Music: vendor under evaluation (docs/MUSIC.md). ``music.MusicProvider`` wraps any
  ``MusicRecogniser``; the AudD adapter is built, ACRCloud and BMAT are not.

Privacy rule enforced by contract: providers must NOT attempt open-web
identification of private individuals. Names for non-public people come only
from production documents, on-screen captions or the programme's own audio.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Protocol, runtime_checkable

from ..animals import AnimalCheck
from ..badges import ClothingBadges
from ..clock import Word
from ..logo_search import LogoSearch
from ..models import (
    Claim,
    DetectedItem,
    Frame,
    PersonCandidate,
    ReleaseRecord,
    SourceCheck,
    TranscriptSegment,
)
from ..photos import FaceFinder
from .gemini_sight import EuropeanSight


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


@runtime_checkable
class FactCheckProvider(Protocol):
    """Finds factual claims and checks each against independent sources (HSE-03).

    ``extract_claims`` reads the transcript and on-screen text and returns every
    claim found, with no limit (HSE-03: "No avoidance"). ``verify`` searches
    only the given domains, making at most ``max_searches`` searches, and reports
    each source's stance. Release Me, not the provider, decides what counts as
    verified (``factcheck.assess_claim``).
    """

    name: str

    def extract_claims(
        self, transcript: list[TranscriptSegment], on_screen: list[DetectedItem]
    ) -> list[Claim]: ...

    def verify(self, claim: Claim, domains: list[str], max_searches: int) -> list[SourceCheck]: ...


class ProviderSet:
    """The bundle of adapters a pipeline run uses."""

    def __init__(
        self,
        name: str,
        faces: FaceProvider,
        visual: list[VisualItemProvider],
        audio: list[AudioProvider],
        speech: SpeechProvider,
        facts: FactCheckProvider | None = None,
        badges: ClothingBadges | None = None,
        animals: AnimalCheck | None = None,
        read_page: Callable[[bytes], str] | None = None,
        read_words: Callable[[bytes], tuple[list[Word], float]] | None = None,
        notices: list[str] | None = None,
        sight: EuropeanSight | None = None,
        logo_search: LogoSearch | None = None,
        find_faces: FaceFinder | None = None,
    ) -> None:
        self.name = name
        self.sight = sight  # the AI picture check, when in use: its real cost goes on the report
        self.logo_search = logo_search  # finds named logos again in other shots, on our own server
        self.notices = notices or []  # said in every report this set makes, such as where material is processed
        self.faces = faces
        self.visual = visual
        self.audio = audio
        self.speech = speech
        self.facts = facts
        self.badges = badges  # unnamed badges on clothing (HSE-08), found on our own server
        self.read_page = read_page  # the words on a picture of a release form
        self.find_faces = find_faces  # the photo on a release form, found on our own server
        self.read_words = read_words  # the words on a broadcast clock, and where each one is
        self.animals = animals  # keeps pets off the list of people, also on our own server
