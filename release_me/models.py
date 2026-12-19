"""Domain models shared by the pipeline, the report and the API."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum

from pydantic import BaseModel, Field

from .pricing import CostSummary


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class JobStatus(str, Enum):
    AWAITING_PAYMENT = "awaiting_payment"
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETE = "complete"
    FAILED = "failed"


class FindingType(str, Enum):
    PERSON = "person"
    LOGO = "logo"
    ARTWORK = "artwork"  # art, photographs, archive footage
    LOCATION = "location"
    MUSIC = "music"


class ClearanceStatus(str, Enum):
    """Clearance verdict. Only a human reviewer can mark something CLEARED."""

    LIKELY_CLEARED = "likely_cleared"
    NEEDS_REVIEW = "needs_review"
    UNCLEARED = "uncleared"
    NOT_REQUIRED = "not_required"


class TimeRange(BaseModel):
    start_s: float = Field(ge=0)
    end_s: float = Field(ge=0)


class Evidence(BaseModel):
    """One reason behind a finding or match, shown in the report."""

    kind: str  # e.g. "face_similarity", "name_match", "web_source", "fingerprint"
    detail: str
    weight: float | None = None
    source_url: str | None = None


# ---------------------------------------------------------------- media


class MediaInfo(BaseModel):
    duration_s: float
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    has_audio: bool


class Frame(BaseModel):
    index: int
    timestamp_s: float
    path: str


# ---------------------------------------------------------------- releases


class ReleaseRecord(BaseModel):
    """A signed release supplied by the production (from CSV/JSON)."""

    release_id: str
    full_name: str
    age: int | None = None
    profession: str | None = None
    location: str | None = None
    release_type: str = "contributor"  # contributor | location | material | music
    signed: bool = True
    reference_image: str | None = None  # path/URI of headshot used for face matching


# ---------------------------------------------------------------- provider outputs


class PersonCandidate(BaseModel):
    """A distinct person tracked across the programme (one face cluster)."""

    track_id: str
    appearances: list[TimeRange]
    thumbnail_frame: int | None = None
    estimated_age_low: int | None = None
    estimated_age_high: int | None = None
    # Name evidence gathered without identifying private individuals from the web:
    on_screen_name: str | None = None  # lower-third / caption OCR
    spoken_name: str | None = None  # transcript
    on_screen_role: str | None = None  # e.g. "Head Chef"
    # Public-figure recognition (celebrity API) — only if enabled in settings.
    public_figure_name: str | None = None
    public_figure_confidence: float | None = None
    # Similarity against production-supplied release reference images: release_id -> 0..1
    reference_similarity: dict[str, float] = Field(default_factory=dict)


class DetectedItem(BaseModel):
    """A logo, artwork, location or music cue returned by a provider."""

    label: str
    finding_type: FindingType
    confidence: float = Field(ge=0, le=1)
    appearances: list[TimeRange]
    attributes: dict[str, str] = Field(default_factory=dict)
    evidence: list[Evidence] = Field(default_factory=list)


# ---------------------------------------------------------------- report


class ReleaseMatch(BaseModel):
    release_id: str
    full_name: str
    confidence: float = Field(ge=0, le=1)
    evidence: list[Evidence]


class Finding(BaseModel):
    finding_id: str
    finding_type: FindingType
    label: str
    confidence: float = Field(ge=0, le=1)
    clearance: ClearanceStatus
    appearances: list[TimeRange]
    attributes: dict[str, str] = Field(default_factory=dict)
    evidence: list[Evidence] = Field(default_factory=list)
    release_match: ReleaseMatch | None = None
    alternative_matches: list[ReleaseMatch] = Field(default_factory=list)


class Report(BaseModel):
    job_id: str
    title: str
    generated_at: datetime = Field(default_factory=utcnow)
    media: MediaInfo
    provider_set: str
    findings: list[Finding]
    unmatched_releases: list[ReleaseRecord] = Field(default_factory=list)
    notices: list[str] = Field(default_factory=list)
    frames_sampled: int = 0
    frames_unique: int = 0
    cost: CostSummary | None = None


class Job(BaseModel):
    job_id: str
    title: str
    status: JobStatus
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    video_filename: str
    duration_s: float | None = None
    quote_pence: int | None = None
    currency: str = "gbp"
    error: str | None = None
