"""Deterministic mock providers so the whole pipeline runs without API keys.

Output is clearly synthetic and every report produced with this set carries a
prominent MOCK notice. Results are derived from frame timestamps and the
supplied release records only. No network calls are made.

The scenario deliberately exercises the compliance rules: a recurring
close-up logo that is also spoken (BRD-02/04/05/06), archive material on
screen with a child (CHD-07), a child whose caption exceeds the agreed
identification level (CHD-04), identifying text (CHD-05/06) and a background
face of undetermined age (CHD-01 fail-safe).
"""

from __future__ import annotations

from pathlib import Path

from ..models import (
    AgeBand,
    Box,
    Claim,
    ClaimOrigin,
    DetectedItem,
    Evidence,
    FindingType,
    Frame,
    PersonCandidate,
    ReleaseRecord,
    SourceCheck,
    SourceStance,
    TimeRange,
    TranscriptSegment,
)
from .base import ProviderSet

MOCK_BRAND = "Example Cola"
MOCK_SPOKEN_FACTS = (
    "The market has traded here since 1250.",
    "The town's hospital treats ten thousand patients a year.",
)
MOCK_CAPTION_FACT = "Population: 52,000"


def _span(frames: list[Frame], start: int, length: int) -> list[TimeRange]:
    chosen = frames[start : start + length] or frames[-1:]
    if not chosen:
        return [TimeRange(start_s=0, end_s=0)]
    return [TimeRange(start_s=chosen[0].timestamp_s, end_s=chosen[-1].timestamp_s)]


def _boxes(ranges: list[TimeRange], x: float, y: float, w: float, h: float) -> list[Box]:
    """One fixed on-screen position at the start and end of each appearance."""
    out: list[Box] = []
    for r in ranges:
        for t in dict.fromkeys((r.start_s, r.end_s)):
            out.append(Box(t_s=t, x=x, y=y, w=w, h=h))
    return out


def age_band_for(age: int | None) -> AgeBand:
    if age is None:
        return AgeBand.UNKNOWN
    if age < 16:
        return AgeBand.UNDER_16
    if age < 18:
        return AgeBand.AGE_16_17
    return AgeBand.ADULT


class MockFaceProvider:
    name = "mock-faces"

    def __init__(self) -> None:
        self.public_figure_calls = 0

    def analyse(self, frames: list[Frame], references: list[ReleaseRecord]) -> list[PersonCandidate]:
        people: list[PersonCandidate] = []
        # Released people: the first three releases plus every minor's release.
        chosen = references[:3] + [r for r in references[3:] if r.is_minor]
        for i, ref in enumerate(chosen):
            caption_only = i == 1
            spans = _span(frames, i, 2)
            people.append(PersonCandidate(
                track_id=f"track-{i + 1}",
                appearances=spans,
                boxes=_boxes(spans, 0.10 + 0.20 * (i % 4), 0.20, 0.12, 0.25),
                thumbnail_frame=frames[min(i, len(frames) - 1)].index if frames else None,
                estimated_age_low=(ref.age - 5) if ref.age else None,
                estimated_age_high=(ref.age + 5) if ref.age else None,
                age_band=age_band_for(ref.age),
                on_screen_name=ref.full_name if caption_only or ref.is_minor else None,
                on_screen_role=ref.profession if caption_only else None,
                spoken_name=ref.full_name.split()[0] if ref.is_minor else None,
                reference_similarity={} if caption_only else {ref.release_id: 0.93},
            ))
        # Unreleased people: two adults (one is a public figure) and one
        # background face whose age could not be estimated.
        middle = len(frames) // 2
        for n, band in enumerate((AgeBand.ADULT, AgeBand.ADULT, AgeBand.UNKNOWN)):
            spans = _span(frames, middle, 1)
            w, h = (0.10, 0.10) if band is AgeBand.UNKNOWN else (0.20, 0.40)  # = max_frame_share
            people.append(PersonCandidate(
                track_id=f"track-{len(people) + 1}",
                appearances=spans,
                boxes=_boxes(spans, 0.05 + 0.30 * n, 0.55, w, h),
                age_band=band,
                estimated_age_low=30 if band is AgeBand.ADULT else None,
                estimated_age_high=45 if band is AgeBand.ADULT else None,
                max_frame_share=0.01 if band is AgeBand.UNKNOWN else 0.08,
            ))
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
        # One held shot, then a brief reappearance in each later sampled frame.
        appearances = _span(frames, 0, 2) + [
            TimeRange(start_s=f.timestamp_s, end_s=f.timestamp_s) for f in frames[2:]
        ]
        return [DetectedItem(
            label=MOCK_BRAND,
            finding_type=FindingType.LOGO,
            confidence=0.91,
            appearances=appearances,
            boxes=_boxes(appearances, 0.55, 0.30, 0.40, 0.45),
            max_frame_share=0.18,
            attributes={"placement": "fridge in shot"},
            evidence=[Evidence(kind="logo_model", detail="Mock logo classifier hit")],
        )]


class MockArtworkProvider:
    name = "mock-artwork"
    price_key = "vision_web"

    def analyse(self, frames: list[Frame]) -> list[DetectedItem]:
        if not frames:
            return []
        return [DetectedItem(
            label="Framed photograph (archive)",
            finding_type=FindingType.ARTWORK,
            confidence=0.74,
            appearances=_span(frames, 1, 3),
            attributes={"web_matches": "2", "likely_origin": "stock library",
                        "material": "archive"},
            evidence=[Evidence(kind="web_source",
                               detail="Mock: visually matching image found on 2 pages",
                               source_url="https://example.com/stock/12345")],
        )]


class MockLocationProvider:
    name = "mock-locations"
    price_key = "vision_landmark"

    def analyse(self, frames: list[Frame]) -> list[DetectedItem]:
        if not frames:
            return []
        return [DetectedItem(
            label="Example Market Square",
            finding_type=FindingType.LOCATION,
            confidence=0.68,
            appearances=_span(frames, 0, max(len(frames), 1)),
            attributes={"lat": "51.5072", "lng": "-0.1276"},
            evidence=[Evidence(kind="landmark_model", detail="Mock landmark detection")],
        )]


class MockTextProvider:
    """On-screen text that can identify or locate a person (CHD-05/06)."""

    name = "mock-ocr"
    price_key = "vision_text"

    def analyse(self, frames: list[Frame]) -> list[DetectedItem]:
        if not frames:
            return []
        return [
            DetectedItem(label="St Mark's Primary School", finding_type=FindingType.IDENTIFIER,
                         confidence=0.95, appearances=_span(frames, 1, 1),
                         attributes={"identifying": "school"}),
            DetectedItem(label="High Street", finding_type=FindingType.IDENTIFIER,
                         confidence=0.90, appearances=_span(frames, len(frames) - 1, 1),
                         attributes={"identifying": "street_sign"}),
            # A caption stating a fact (HSE-03), not identifying anyone.
            DetectedItem(label=MOCK_CAPTION_FACT, finding_type=FindingType.IDENTIFIER,
                         confidence=0.97, appearances=_span(frames, 0, 1),
                         attributes={"text_kind": "caption"}),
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
                attributes={"category": "commercial", "isrc": "XX-XXX-00-00000",
                            "label": "Example Records", "composer": "Example Composer"},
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


class MockSpeechProvider:
    name = "mock-speech"

    def transcribe(self, audio_path: Path | None, duration_s: float) -> list[TranscriptSegment]:
        if audio_path is None:
            return []
        return [
            TranscriptSegment(start_s=0.0, end_s=min(2.0, duration_s),
                              text=f"Grab an {MOCK_BRAND} from the fridge."),
            TranscriptSegment(start_s=min(2.0, duration_s), end_s=duration_s,
                              text=f"Welcome back to the market. {MOCK_SPOKEN_FACTS[0]} "
                                   f"{MOCK_SPOKEN_FACTS[1]}"),
        ]


class MockFactCheckProvider:
    """Three claims, one of each outcome: verified, partially verified, disputed.

    Source URLs are on real approved domains but use made-up ``/mock/`` paths;
    they are placeholders, not citations.
    """

    name = "mock-factcheck"

    def extract_claims(
        self, transcript: list[TranscriptSegment], on_screen: list[DetectedItem], max_claims: int
    ) -> list[Claim]:
        claims: list[Claim] = []
        for seg in transcript:
            for text in MOCK_SPOKEN_FACTS:
                if text in seg.text:
                    claims.append(Claim(claim_id=f"C{len(claims) + 1}", text=text,
                                        origin=ClaimOrigin.SPEECH,
                                        start_s=seg.start_s, end_s=seg.end_s))
        for item in on_screen:
            if item.attributes.get("text_kind") == "caption" and item.appearances:
                claims.append(Claim(claim_id=f"C{len(claims) + 1}", text=item.label,
                                    origin=ClaimOrigin.ON_SCREEN,
                                    start_s=item.appearances[0].start_s,
                                    end_s=item.appearances[0].end_s))
        return claims[: max(max_claims, 0)]

    def verify(self, claim: Claim, domains: list[str], max_searches: int) -> list[SourceCheck]:
        def src(host: str, stance: SourceStance, excerpt: str | None = None) -> SourceCheck:
            return SourceCheck(url=f"https://{host}/mock/{claim.claim_id.lower()}",
                               title=f"Mock source on {host}", stance=stance, excerpt=excerpt)

        if claim.text == MOCK_SPOKEN_FACTS[0]:  # verified: three bodies + one unapproved
            return [src("historicengland.org.uk", SourceStance.SUPPORTS),
                    src("www.nationalarchives.gov.uk", SourceStance.SUPPORTS),
                    src("www.gov.uk", SourceStance.SUPPORTS),
                    src("en.wikipedia.org", SourceStance.SUPPORTS)][: max_searches + 1]
        if claim.text == MOCK_SPOKEN_FACTS[1]:  # partial: one body, seen on two of its sites
            return [src("www.nhs.uk", SourceStance.SUPPORTS),
                    src("digital.nhs.uk", SourceStance.SUPPORTS)]
        return [src("www.ons.gov.uk", SourceStance.CONTRADICTS, "Population 51,200"),
                src("www.gov.uk", SourceStance.SUPPORTS)]


def build_mock_set() -> ProviderSet:
    return ProviderSet(
        name="mock",
        faces=MockFaceProvider(),
        visual=[MockLogoProvider(), MockArtworkProvider(), MockLocationProvider(),
                MockTextProvider()],
        audio=[MockMusicProvider()],
        speech=MockSpeechProvider(),
        facts=MockFactCheckProvider(),
    )
