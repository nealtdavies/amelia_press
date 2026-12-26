"""Domain models shared by the pipeline, the report and the API."""

from __future__ import annotations

from datetime import date, datetime, UTC
from enum import Enum

from pydantic import BaseModel, Field

from .pricing import CostSummary


def utcnow() -> datetime:
    return datetime.now(UTC)


# How long the video and pictures of a finished scan are kept, in days, as a project may choose (retention.py)
FOOTAGE_DAYS = (1, 2, 3)
DEFAULT_FOOTAGE_DAYS = 3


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
    FACT = "fact"  # a factual claim spoken or shown on screen (HSE-03)
    # Internal only: OCR'd identifying text (school name, street sign, number plate).
    # Never reported as a standalone finding; attached to child findings (CHD-05/06).
    IDENTIFIER = "identifier"


class AgeBand(str, Enum):
    """BBC Editorial Guidelines 9.1: child = under 16; young person = 16-17."""

    UNDER_16 = "under_16"
    AGE_16_17 = "age_16_17"
    ADULT = "adult"
    UNKNOWN = "unknown"  # treated as a possible minor (fail-safe)
    # Estimated, and neither clearly young nor clearly adult: looks in the teens or twenties, or was
    # seen too briefly to say. Gets one age-check flag (HSE-04) and is hidden like a possible minor.
    AGE_CHECK = "age_check"


class IdentificationLevel(str, Enum):
    """Identifying information agreed for a minor (BBC Editorial Guidelines 9.4.6)."""

    FULL = "full"
    FIRST_NAME = "first_name"
    NONE = "none"


class Severity(str, Enum):
    INFO = "info"
    WARN = "warn"
    HIGH = "high"


class ClearanceStatus(str, Enum):
    """Clearance verdict. Only a human reviewer can mark something CLEARED."""

    LIKELY_CLEARED = "likely_cleared"
    NEEDS_REVIEW = "needs_review"
    UNCLEARED = "uncleared"
    NOT_REQUIRED = "not_required"


class TimeRange(BaseModel):
    start_s: float = Field(ge=0)
    end_s: float = Field(ge=0)


class Box(BaseModel):
    """Where something is on screen at one sampled moment. Coordinates are fractions
    of frame width/height (0..1), origin top-left, so they survive any resolution."""

    t_s: float = Field(ge=0)
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(ge=0, le=1)
    h: float = Field(ge=0, le=1)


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
    bitrate_bps: int | None = None  # video stream if declared, else the whole file; None if unknown
    timecode: str | None = None  # of the first frame, where the file carries one


class QualityStatus(str, Enum):
    OK = "ok"  # meets the minimum bitrate: shown as a tick
    LOW = "low"  # below it: shown as a warning, upload still accepted
    UNKNOWN = "unknown"  # no bitrate could be measured


class QualityCheck(BaseModel):
    """Is the upload good enough for the analysis to see small logos and distant faces?"""

    status: QualityStatus
    mbps: float | None = None
    minimum_mbps: float
    recommended_mbps: float
    message: str


class Frame(BaseModel):
    index: int
    timestamp_s: float
    path: str
    # When the picture next changed, if known (keyframes.unique_frames). Says how long a still shot was held.
    until_s: float | None = None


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
    # Minors (BBC Editorial Guidelines 9.4.3-9.4.6)
    is_minor: bool = False
    consent_by: str | None = None  # parent | guardian | head teacher | local authority
    identification_allowed: IdentificationLevel = IdentificationLevel.FULL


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
    age_band: AgeBand = AgeBand.UNKNOWN
    under_20_chance: float | None = Field(default=None, ge=0, le=1)  # the age model's average for this person
    max_frame_share: float | None = Field(default=None, ge=0, le=1)
    boxes: list[Box] = Field(default_factory=list)
    # How many times this person's face was seen, and how many of those were large and sharp enough
    # to trust for identity (see face_grouping.py). Few clear sightings means a brief appearance.
    sightings: int = Field(default=0, ge=0)
    clear_sightings: int = Field(default=0, ge=0)


class TranscriptSegment(BaseModel):
    start_s: float = Field(ge=0)
    end_s: float = Field(ge=0)
    text: str


class ClaimOrigin(str, Enum):
    SPEECH = "speech"
    ON_SCREEN = "on_screen"


class Claim(BaseModel):
    """A check-worthy factual statement, spoken or shown as text."""

    claim_id: str
    text: str
    origin: ClaimOrigin
    start_s: float = Field(ge=0)
    end_s: float = Field(ge=0)


class SourceStance(str, Enum):
    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    UNCLEAR = "unclear"


class SourceCheck(BaseModel):
    """One source consulted for a claim, and what it says about it."""

    url: str  # the publisher's site: decides whether the source is approved
    title: str
    stance: SourceStance
    excerpt: str | None = None
    page: str | None = None  # a link to the page itself, where the search gives one


class DetectedItem(BaseModel):
    """A logo, artwork, location or music cue returned by a provider."""

    label: str
    finding_type: FindingType
    confidence: float = Field(ge=0, le=1)
    appearances: list[TimeRange]
    attributes: dict[str, str] = Field(default_factory=dict)
    evidence: list[Evidence] = Field(default_factory=list)
    max_frame_share: float | None = Field(default=None, ge=0, le=1)  # largest box / frame area
    boxes: list[Box] = Field(default_factory=list)


# ---------------------------------------------------------------- report


class RuleFlag(BaseModel):
    """A compliance rule triggered by a finding; rule_id resolves in rules.RULES."""

    rule_id: str
    severity: Severity
    message: str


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
    flags: list[RuleFlag] = Field(default_factory=list)
    boxes: list[Box] = Field(default_factory=list)


class ClockField(BaseModel):
    label: str
    value: str


class ShowData(BaseModel):
    """What came before the programme on the master, and what the broadcast clock says."""

    bars: TimeRange | None = None
    clock: TimeRange | None = None
    clock_frame: int | None = None
    programme_start_s: float = 0.0
    fields: list[ClockField] = Field(default_factory=list)
    other_text: list[str] = Field(default_factory=list)  # written on the clock without a label
    unread: str | None = None  # why the clock's words could not be read
    differences: list[str] = Field(default_factory=list)  # from what was typed in, or from the file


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
    series: str | None = None
    transmission_date: date | None = None
    transcript: list[TranscriptSegment] = Field(default_factory=list)
    # Timestamp (s) of every sampled frame; frame i is frames/frame_{i+1:06d}.jpg. Lets a
    # detection's Box.t_s be matched to its frame. Empty on reports made before this existed.
    frame_times: list[float] = Field(default_factory=list)
    show_data: ShowData | None = None  # None on reports made before this existed


class Job(BaseModel):
    job_id: str
    title: str
    status: JobStatus
    footage_days: int = Field(default=DEFAULT_FOOTAGE_DAYS, ge=FOOTAGE_DAYS[0], le=FOOTAGE_DAYS[-1])
    footage_until: datetime | None = None  # set when the scan finishes: when the video and pictures are deleted
    footage_removed: bool = False
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    video_filename: str
    duration_s: float | None = None
    quote_pence: int | None = None
    quality: QualityCheck | None = None
    currency: str = "gbp"
    error: str | None = None
    series: str | None = None
    transmission_date: date | None = None
    company_id: str | None = None  # whose it is; nobody else can see it
    episode_id: str | None = None  # None for a one-off programme sent straight to the API
    free_test: bool = False
    fact_check: bool = True  # bought at checkout; jobs saved before it was a choice included it
    attempts: int = 0  # times a scan of it has been started
    execution: str | None = None  # the Cloud Run execution scanning it, when a scan gets a computer of its own
    queued_at: datetime | None = None  # when it was paid for: scans waiting for a computer start in this order
    started_at: datetime | None = None  # when its computer was asked for
    ended_at: datetime | None = None  # when its computer was first seen to have stopped without a report
    own_brands: list[str] = Field(default_factory=list)  # the channel's and producer's: not flagged as branding
