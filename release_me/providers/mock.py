"""Deterministic mock providers so the whole pipeline runs without API keys.

Output is clearly synthetic and every report produced with this set carries a
prominent MOCK notice. Results are derived from frame timestamps and the
supplied release records only — no network calls are made.
"""

from __future__ import annotations

from pathlib import Path

from ..models import (
    DetectedItem,
    Evidence,
    FindingType,
    Frame,
    PersonCandidate,
    ReleaseRecord,
    TimeRange,
)
from .base import ProviderSet


def _span(frames: list[Frame], start: int, length: int) -> list[TimeRange]:
    chosen = frames[start : start + length] or frames[-1:]
    if not chosen:
        return [TimeRange(start_s=0, end_s=0)]
    return [TimeRange(start_s=chosen[0].timestamp_s, end_s=chosen[-1].timestamp_s)]


class MockFaceProvider:
    name = "mock-faces"

    def __init__(self) -> None:
        self.public_figure_calls = 0

    def analyse(self, frames: list[Frame], references: list[ReleaseRecord]) -> list[PersonCandidate]:
        people: list[PersonCandidate] = []
        # One tracked person per release record: strong reference similarity
        # for the first and third, caption-only evidence for the second.
        for i, ref in enumerate(references[:3]):
            people.append(
                PersonCandidate(
                    track_id=f"track-{i + 1}",
                    appearances=_span(frames, i, 2),
                    thumbnail_frame=frames[min(i, len(frames) - 1)].index if frames else None,
                    estimated_age_low=(ref.age - 5) if ref.age else None,
                    estimated_age_high=(ref.age + 5) if ref.age else None,
                    on_screen_name=ref.full_name if i == 1 else None,
                    on_screen_role=ref.profession if i == 1 else None,
                    reference_similarity={ref.release_id: 0.93} if i != 1 else {},
                )
            )
        # Two people with no release evidence: one private, one public figure.
        for _ in range(2):
            people.append(
                PersonCandidate(
                    track_id=f"track-{len(people) + 1}",
                    appearances=_span(frames, len(frames) // 2 + len(people) % 2, 1),
                    estimated_age_low=30,
                    estimated_age_high=45,
                )
            )
        return people

    def lookup_public_figures(self, people: list[PersonCandidate], limit: int) -> int:
        looked_up = people[: max(limit, 0)]
        if looked_up:  # deterministic: the last person looked up is "recognised"
            looked_up[-1].public_figure_name = "Example Public Figure"
            looked_up[-1].public_figure_confidence = 0.97
        self.public_figure_calls += len(looked_up)
        return len(looked_up)


class MockLogoProvider:
    name = "mock-logos"
    price_key = "vision_logo"

    def analyse(self, frames: list[Frame]) -> list[DetectedItem]:
        if not frames:
            return []
        return [
            DetectedItem(
                label="Example Cola",
                finding_type=FindingType.LOGO,
                confidence=0.91,
                appearances=_span(frames, 0, 2),
                attributes={"placement": "background signage", "prominence": "low"},
                evidence=[Evidence(kind="logo_model", detail="Mock logo classifier hit")],
            )
        ]


class MockArtworkProvider:
    name = "mock-artwork"
    price_key = "vision_web"

    def analyse(self, frames: list[Frame]) -> list[DetectedItem]:
        if not frames:
            return []
        return [
            DetectedItem(
                label="Framed photograph (archive)",
                finding_type=FindingType.ARTWORK,
                confidence=0.74,
                appearances=_span(frames, 1, 1),
                attributes={"web_matches": "2", "likely_origin": "stock library"},
                evidence=[
                    Evidence(
                        kind="web_source",
                        detail="Mock: visually matching image found on 2 pages",
                        source_url="https://example.com/stock/12345",
                    )
                ],
            )
        ]


class MockLocationProvider:
    name = "mock-locations"
    price_key = "vision_landmark"

    def analyse(self, frames: list[Frame]) -> list[DetectedItem]:
        if not frames:
            return []
        return [
            DetectedItem(
                label="Example Market Square",
                finding_type=FindingType.LOCATION,
                confidence=0.68,
                appearances=_span(frames, 0, max(len(frames), 1)),
                attributes={"lat": "51.5072", "lng": "-0.1276"},
                evidence=[Evidence(kind="landmark_model", detail="Mock landmark detection")],
            )
        ]


class MockMusicProvider:
    name = "mock-music"

    def analyse(
        self, audio_path: Path | None, duration_s: float, max_requests: int
    ) -> list[DetectedItem]:
        if audio_path is None or max_requests <= 0:
            return []
        end = round(min(duration_s, 30.0), 2)
        return [
            DetectedItem(
                label="Example Track — Example Artist",
                finding_type=FindingType.MUSIC,
                confidence=0.88,
                appearances=[TimeRange(start_s=0, end_s=end)],
                attributes={
                    "category": "commercial",
                    "isrc": "XX-XXX-00-00000",
                    "label": "Example Records",
                    "composer": "Example Composer",
                },
                evidence=[Evidence(kind="fingerprint", detail="Mock audio fingerprint match")],
            ),
            DetectedItem(
                label="Upbeat Corporate 04 — Example Production Library",
                finding_type=FindingType.MUSIC,
                confidence=0.81,
                appearances=[TimeRange(start_s=end, end_s=round(duration_s, 2))],
                attributes={"category": "production_library", "library": "Example Library"},
                evidence=[Evidence(kind="fingerprint", detail="Mock library catalogue match")],
            ),
        ]


def build_mock_set() -> ProviderSet:
    return ProviderSet(
        name="mock",
        faces=MockFaceProvider(),
        visual=[MockLogoProvider(), MockArtworkProvider(), MockLocationProvider()],
        audio=[MockMusicProvider()],
    )
