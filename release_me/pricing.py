"""Unit prices, per-job cost planning and the budget guard.

Every price is a first-tier, US-region list price taken from the vendor's own
published price list on the date shown. ``verified=False`` marks figures that
are not published and must be replaced by a vendor quote.

Sources:
  AWS price-list files: https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/
      {AmazonRekognition, transcribe, AmazonEC2, AmazonS3}/current/us-east-1/
  Google Cloud Vision pricing: https://cloud.google.com/vision/pricing
"""

from __future__ import annotations

import math
from dataclasses import dataclass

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
        UnitPrice("vision_text", "Google Vision TEXT_DETECTION (OCR)", 0.0015, "image",
                  "cloud.google.com/vision/pricing", "2026-12-19"),
        UnitPrice("transcribe", "AWS Transcribe standard batch", 0.0001, "second",
                  "AWS price list (transcribe)", "2026-11-21"),
        UnitPrice("acrcloud", "ACRCloud music identification (10 s window)", 0.0058, "request",
                  "dBpoweramp forum, 2020; not published, quote required", "2020", verified=False),
        UnitPrice("compute", "AWS EC2 c7i.2xlarge on-demand Linux", 0.357, "hour",
                  "AWS price list (AmazonEC2)", "2026-12-01"),
        UnitPrice("storage", "AWS S3 Standard", 0.023, "GB-month",
                  "AWS price list (AmazonS3)", "2026-12"),
    )
}

MUSIC_WINDOW_S = 10.0


@dataclass(frozen=True)
class StageCaps:
    """Hard ceilings on paid calls per job, independent of programme length."""

    logo_frames: int = 600
    landmark_frames: int = 300
    web_frames: int = 100
    text_frames: int = 300
    celebrity_faces: int = 100
    music_requests: int = 300
    # Worker time budgeted per programme hour. Measured ffmpeg extraction is ~142 CPU-s per
    # 45 min (720p); the remainder is headroom for local face detection (not yet measured).
    compute_hours_per_programme_hour: float = 4 / 3  # = 1 worker-hour per 45 min
    min_compute_hours: float = 0.05
    source_retention_days: float = 1.0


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
    text_frames: int
    celebrity_faces: int
    music_requests: int
    transcribe_seconds: float
    compute_hours: float
    storage_gb_months: float
    trimmed: dict[str, int]

    def cost(self, budget_usd: float) -> CostSummary:
        lines = [
            line("rekognition_image", self.celebrity_faces),
            line("vision_logo", self.logo_frames),
            line("vision_landmark", self.landmark_frames),
            line("vision_web", self.web_frames),
            line("vision_text", self.text_frames),
            line("transcribe", self.transcribe_seconds),
            line("acrcloud", self.music_requests),
            line("compute", self.compute_hours),
            line("storage", self.storage_gb_months),
        ]
        return CostSummary(budget_usd=budget_usd, total_usd=round(sum(l.usd for l in lines), 4),
                           lines=lines, trimmed=dict(self.trimmed))


# Trim order when over budget: least critical stage first. OCR is trimmed late
# because it feeds child-identification checks (CHD-05/06).
_TRIM_ORDER = ("web_frames", "landmark_frames", "logo_frames", "celebrity_faces",
               "text_frames", "music_requests")
_PRICE_OF = {"web_frames": "vision_web", "landmark_frames": "vision_landmark",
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
) -> CallPlan:
    """Allocate paid calls within the caps, then trim until the job fits the budget."""
    plan = CallPlan(
        logo_frames=min(unique_frames, caps.logo_frames),
        landmark_frames=min(unique_frames, caps.landmark_frames),
        web_frames=min(unique_frames, caps.web_frames),
        text_frames=min(unique_frames, caps.text_frames),
        celebrity_faces=min(face_clusters, caps.celebrity_faces) if public_figures else 0,
        music_requests=min(math.ceil(duration_s / MUSIC_WINDOW_S), caps.music_requests)
        if has_audio else 0,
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
