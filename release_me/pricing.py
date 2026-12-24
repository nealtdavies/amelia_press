"""Unit prices, per-job cost planning and the budget guard.

Every price is a first-tier, US-region list price taken from the vendor's own
published price list on the date shown. ``verified=False`` marks figures that
are not published and must be replaced by a vendor quote.

Sources:
  AWS price-list files: https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/
      {AmazonRekognition, AmazonEC2, AmazonS3}/current/us-east-1/
  Google Cloud Vision pricing: https://cloud.google.com/vision/pricing
  Google Cloud Speech-to-Text pricing: https://cloud.google.com/speech-to-text/pricing
      (v1 API, Standard models, "without data logging": $0.024 per minute after the first
      60 free minutes a month; billed per second. Data logging is opt-in and never used.)
  Gemini pricing (tokens, search grounding): https://aistudio.google.com/docs/pricing
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

from pydantic import BaseModel


@dataclass(frozen=True)
class UnitPrice:
    key: str
    description: str
    usd_per_unit: float
    unit: str
    source: str
    as_of: str
    verified: bool = True


PRICES: dict[str, UnitPrice] = {
    p.key: p
    for p in (
        UnitPrice("rekognition_image", "AWS Rekognition image API (e.g. RecognizeCelebrities)",
                  0.001, "image", "AWS price list (AmazonRekognition)", "2026-09-11"),
        UnitPrice("vision_logo", "Google Vision LOGO_DETECTION", 0.0015, "image",
                  "cloud.google.com/vision/pricing", "2026-12-19"),
        UnitPrice("vision_landmark", "Google Vision LANDMARK_DETECTION", 0.0015, "image",
                  "cloud.google.com/vision/pricing", "2026-12-19"),
        UnitPrice("vision_web", "Google Vision WEB_DETECTION", 0.0035, "image",
                  "cloud.google.com/vision/pricing", "2026-12-19"),
        UnitPrice("vision_object", "Google Vision OBJECT_LOCALIZATION", 0.00225, "image",
                  "cloud.google.com/vision/pricing", "2026-12-22"),
        UnitPrice("vision_text", "Google Vision TEXT_DETECTION (OCR)", 0.0015, "image",
                  "cloud.google.com/vision/pricing", "2026-12-19"),
        UnitPrice("transcribe", "Google Cloud Speech-to-Text v1 standard, no data logging",
                  0.024 / 60, "second", "cloud.google.com/speech-to-text/pricing", "2026-12-20"),
        UnitPrice("acrcloud", "ACRCloud music identification (10 s window)", 0.0058, "request",
                  "dBpoweramp forum, 2020; not published, quote required", "2020", verified=False),
        UnitPrice("compute", "AWS EC2 c7i.2xlarge on-demand Linux", 0.357, "hour",
                  "AWS price list (AmazonEC2)", "2026-12-01"),
        UnitPrice("storage", "AWS S3 Standard", 0.023, "GB-month",
                  "AWS price list (AmazonS3)", "2026-12"),
        UnitPrice("gemini_input", "Gemini 4 Hydrogen input tokens (incl. search results)",
                  1.65 / 1_000_000, "token",
                  "cloud.google.com/vertex-ai/generative-ai/pricing (non-global)", "2026-12-24"),
        UnitPrice("gemini_output", "Gemini 4 Hydrogen output tokens (incl. thinking)", 8.25 / 1_000_000, "token",
                  "cloud.google.com/vertex-ai/generative-ai/pricing (non-global)", "2026-12-24"),
        # The published price of Google Search grounding after the free monthly allowance. The price of the
        # no-retention "enterprise" search used by default was not confirmed, so this line says unverified.
        UnitPrice("web_search", "Google web search grounding", 14.0 / 1000, "search",
                  "aistudio.google.com/docs/pricing", "2026-12-22", verified=False),
    )
}

MUSIC_WINDOW_S = 10.0

# The caps and the budget are set for a programme of this length. A longer programme gets
# them multiplied by its length over this, so a 3-hour show is covered as thoroughly as a
# 45-minute one. A shorter programme keeps the full amounts: it cannot use them, and cutting
# them would only risk trimming coverage for no saving.
BASE_PROGRAMME_S = 45 * 60


def scale_factor(duration_s: float) -> float:
    """1 up to 45 minutes, then proportional to length (a 3-hour programme gives 4)."""
    return max(1.0, duration_s / BASE_PROGRAMME_S)


@dataclass(frozen=True)
class StageCaps:
    """Hard ceilings on paid calls per job, independent of programme length."""

    logo_frames: int = 600
    landmark_frames: int = 300
    web_frames: int = 60  # only exact copies count, so this stage finds little; pictures matter more
    object_frames: int = 240
    text_frames: int = 300
    celebrity_faces: int = 100
    music_requests: int = 300
    # Fact checking (HSE-03). Every claim found is checked: there is no claim cap,
    # and verification is outside the budget guard (CostSummary.outside_budget_usd).
    # Prices are verified; the token volumes are planning estimates to be replaced
    # with measured usage from real runs.
    # Follow-up calls on what the stages above found, set aside in the plan: pictures looked up online,
    # and logos whose lettering is read.
    picture_lookups: int = 40
    logo_readings: int = 60  # the lettering on every logo and badge found
    badge_looks: int = 96  # close-ups of clothing, examined on our own server at no charge per picture
    searches_per_claim: int = 3  # one per independent source sought
    extract_prompt_tokens: int = 3_000
    extract_tokens_per_minute: int = 200  # ~150 spoken words a minute
    extract_output_tokens: int = 4_000
    claim_input_tokens: int = 20_000  # search results are billed as input
    claim_output_tokens: int = 1_500
    # Worker time budgeted per programme hour. Measured ffmpeg extraction is ~142 CPU-s per
    # 45 min (720p); the remainder is headroom for local face detection (not yet measured).
    compute_hours_per_programme_hour: float = 4 / 3  # = 1 worker-hour per 45 min
    min_compute_hours: float = 0.05
    source_retention_days: float = 1.0

    def scaled(self, factor: float) -> StageCaps:
        """The per-stage ceilings multiplied for a longer programme. Token estimates and the
        compute rate are per unit of work already, so they are left alone."""
        grow = {name: math.ceil(getattr(self, name) * factor) for name in
                ("logo_frames", "landmark_frames", "web_frames", "object_frames", "text_frames",
                 "picture_lookups", "logo_readings", "badge_looks", "celebrity_faces", "music_requests")}
        return replace(self, **grow)


class CostLine(BaseModel):
    key: str
    description: str
    quantity: float
    unit: str
    usd: float
    verified: bool


class CostSummary(BaseModel):
    budget_usd: float
    total_usd: float
    lines: list[CostLine]
    trimmed: dict[str, int] = {}  # stage -> units dropped to stay within budget
    # Fact verification (HSE-03): included in total_usd, never limited by the budget.
    outside_budget_usd: float = 0.0


def line(key: str, quantity: float) -> CostLine:
    p = PRICES[key]
    return CostLine(key=key, description=p.description, quantity=round(quantity, 3),
                    unit=p.unit, usd=round(quantity * p.usd_per_unit, 4), verified=p.verified)


@dataclass
class CallPlan:
    """How many paid units each stage may use for one job."""

    logo_frames: int
    landmark_frames: int
    web_frames: int
    object_frames: int
    text_frames: int
    picture_lookups: int  # planned, then replaced by the number made
    logo_readings: int
    celebrity_faces: int
    music_requests: int
    fact_claims: int  # 0 at planning; set to the number of claims found and checked
    searches_per_claim: int
    gemini_input_tokens_fixed: int  # claim extraction
    gemini_output_tokens_fixed: int
    claim_input_tokens: int
    claim_output_tokens: int
    transcribe_seconds: float
    compute_hours: float
    storage_gb_months: float
    trimmed: dict[str, int]
    # (input tokens, output tokens, searches) reported by the vendor for the whole fact stage.
    # Set after the stage has run; until then, and for vendors that report nothing, estimates are used.
    measured_facts: tuple[int, int, int] | None = None
    # (input tokens, output tokens) the AI picture check used. Set when it looked at the frames in place of
    # Vision's logo, landmark and object services, which are then not paid for.
    measured_pictures: tuple[int, int] | None = None

    def cost(self, budget_usd: float) -> CostSummary:
        tokens_in = self.gemini_input_tokens_fixed + self.fact_claims * self.claim_input_tokens
        tokens_out = self.gemini_output_tokens_fixed + self.fact_claims * self.claim_output_tokens
        searches = self.fact_claims * self.searches_per_claim
        outside = self.fact_claims * self.claim_usd()
        if self.measured_facts is not None:
            tokens_in, tokens_out, searches = self.measured_facts
            outside = (tokens_in * PRICES["gemini_input"].usd_per_unit
                       + tokens_out * PRICES["gemini_output"].usd_per_unit
                       + searches * PRICES["web_search"].usd_per_unit) if self.fact_claims else 0.0
        ai = self.measured_pictures is not None
        seen_in, seen_out = self.measured_pictures or (0, 0)
        lines = [
            line("rekognition_image", self.celebrity_faces),
            line("vision_logo", 0 if ai else self.logo_frames),
            line("vision_landmark", 0 if ai else self.landmark_frames),
            line("vision_web", self.web_frames + self.picture_lookups),
            line("vision_object", 0 if ai else self.object_frames),
            line("vision_text", self.text_frames + self.logo_readings),
            line("transcribe", self.transcribe_seconds),
            line("acrcloud", self.music_requests),
            line("gemini_input", tokens_in + seen_in),
            line("gemini_output", tokens_out + seen_out),
            line("web_search", searches),
            line("compute", self.compute_hours),
            line("storage", self.storage_gb_months),
        ]
        return CostSummary(budget_usd=budget_usd, total_usd=round(sum(line.usd for line in lines), 4),
                           lines=lines, trimmed=dict(self.trimmed),
                           outside_budget_usd=round(outside, 4))

    def skip_extraction(self) -> None:
        """No transcript and no on-screen text: nothing to extract claims from."""
        self.gemini_input_tokens_fixed = self.gemini_output_tokens_fixed = 0
        self.fact_claims = 0

    def claim_usd(self) -> float:
        """Cost of verifying one claim."""
        return (self.claim_input_tokens * PRICES["gemini_input"].usd_per_unit
                + self.claim_output_tokens * PRICES["gemini_output"].usd_per_unit
                + self.searches_per_claim * PRICES["web_search"].usd_per_unit)


# Trim order when over budget: least critical stage first. OCR is trimmed late
# because it feeds child-identification checks (CHD-05/06) and on-screen facts.
# Fact checking is never trimmed (HSE-03): claim extraction is a fixed cost, and
# verification is paid outside the budget for every claim found.
# The checks that look at frames, by price key.
FRAME_STAGES = frozenset({"vision_logo", "vision_landmark", "vision_web", "vision_object", "vision_text"})
_TRIM_ORDER = ("web_frames", "object_frames", "landmark_frames", "logo_frames", "celebrity_faces",
               "text_frames", "music_requests")
_PRICE_OF = {"web_frames": "vision_web", "object_frames": "vision_object",
             "landmark_frames": "vision_landmark",
             "logo_frames": "vision_logo", "celebrity_faces": "rekognition_image",
             "text_frames": "vision_text", "music_requests": "acrcloud"}


def plan_calls(
    *,
    duration_s: float,
    unique_frames: int,
    face_clusters: int,
    source_gb: float,
    budget_usd: float,
    caps: StageCaps = StageCaps(),
    has_audio: bool = True,
    public_figures: bool = True,
    fact_checking: bool = True,
    music: bool = True,
    connected: frozenset[str] = FRAME_STAGES,
) -> CallPlan:
    """Allocate paid calls within the caps, then trim until the job fits the budget.

    ``connected`` holds the price keys of the picture checks that will actually run: nothing is planned, costed
    or reported as examined for one that is not connected.
    """
    def frames(key: str, cap: int) -> int:
        return min(unique_frames, cap) if key in connected else 0

    plan = CallPlan(
        logo_frames=frames("vision_logo", caps.logo_frames),
        landmark_frames=frames("vision_landmark", caps.landmark_frames),
        web_frames=frames("vision_web", caps.web_frames),
        object_frames=frames("vision_object", caps.object_frames),
        # A picture is looked up only where both the picture check and the online search run.
        picture_lookups=frames("vision_web", caps.picture_lookups) if "vision_object" in connected else 0,
        logo_readings=frames("vision_logo", caps.logo_readings),
        text_frames=frames("vision_text", caps.text_frames),
        celebrity_faces=min(face_clusters, caps.celebrity_faces) if public_figures else 0,
        music_requests=min(math.ceil(duration_s / MUSIC_WINDOW_S), caps.music_requests)
        if has_audio and music else 0,
        fact_claims=0,
        searches_per_claim=caps.searches_per_claim,
        gemini_input_tokens_fixed=(caps.extract_prompt_tokens + math.ceil(
            duration_s / 60 * caps.extract_tokens_per_minute)) if fact_checking else 0,
        gemini_output_tokens_fixed=caps.extract_output_tokens if fact_checking else 0,
        claim_input_tokens=caps.claim_input_tokens,
        claim_output_tokens=caps.claim_output_tokens,
        transcribe_seconds=duration_s if has_audio else 0.0,
        compute_hours=max(caps.min_compute_hours,
                          duration_s / 3600 * caps.compute_hours_per_programme_hour),
        storage_gb_months=source_gb * caps.source_retention_days / 30.0,
        trimmed={},
    )
    over = plan.cost(budget_usd).total_usd - budget_usd
    for stage in _TRIM_ORDER:
        if over <= 0:
            break
        unit_cost = PRICES[_PRICE_OF[stage]].usd_per_unit
        current = getattr(plan, stage)
        drop = min(current, math.ceil(over / unit_cost))
        if drop:
            setattr(plan, stage, current - drop)
            plan.trimmed[stage] = drop
            over -= drop * unit_cost
    if over > 0:
        raise BudgetError(
            f"Fixed costs exceed the ${budget_usd:.2f} budget even with all optional calls removed"
        )
    return plan


class BudgetError(RuntimeError):
    pass
