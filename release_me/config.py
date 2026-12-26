"""Application configuration, read once from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ALLOWED_VIDEO_EXTENSIONS: frozenset[str] = frozenset(
    {".mp4", ".mov", ".mxf", ".mkv", ".avi", ".m4v", ".webm"}
)
ALLOWED_RELEASE_EXTENSIONS: frozenset[str] = frozenset({".csv", ".json"})


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """Immutable runtime settings."""

    data_dir: Path
    shared_jobs_dir: Path | None  # where jobs' files go when other computers need to reach them
    cloud_run_job: str  # empty: scans run on this machine
    upload_bucket: str  # empty: uploads come through this server; else the browser sends them to this bucket
    firestore_project: str  # empty: the database is a file in data_dir; else Firestore in this Google project
    firestore_database: str
    scheduler_account: str  # the service account whose calls run the housekeeping (housekeeping.py)
    max_upload_bytes: int
    max_duration_s: float
    min_bitrate_mbps: float
    recommended_bitrate_mbps: float
    scene_threshold: float
    price_pence: int  # the price of price_minutes of programme; other lengths pay in proportion
    price_minutes: int
    fact_price_pence: int  # added to price_pence when fact checking is bought
    currency: str
    billing_mode: str
    testers: frozenset[str]  # email addresses that may start a company on a public site with no payments (billing.py)
    provider_set: str
    allow_public_figure_recognition: bool
    budget_usd_per_45_min: float
    face_model_dir: Path | None
    music_vendor: str
    delete_source_after_processing: bool
    keep_proxy: bool
    proxy_height: int
    auth_mode: str
    base_url: str
    google_client_id: str
    microsoft_client_id: str
    free_test_minutes: int
    scans_at_once: int
    min_free_bytes: int  # disk left free for the scans themselves; uploads that would eat into it are refused
    # Who runs the website, as the legal pages state it (legal.py)
    legal_name: str
    legal_address: str
    legal_email: str
    legal_company_number: str
    legal_vat_number: str
    legal_ico_number: str
    legal_approved: bool  # a solicitor has checked the documents: until then they say they are drafts
    # Secrets: never shown when the settings are printed or logged.
    session_secret: str = field(repr=False)
    google_client_secret: str = field(repr=False)
    microsoft_client_secret: str = field(repr=False)

    @property
    def jobs_dir(self) -> Path:
        """Where each job's files are kept."""
        return self.shared_jobs_dir or self.data_dir / "jobs"

    @classmethod
    def from_env(cls) -> Settings:
        shared = os.environ.get("RELEASE_ME_JOBS_DIR", "").strip()
        return cls(
            data_dir=Path(os.environ.get("RELEASE_ME_DATA_DIR", "./data")).resolve(),
            shared_jobs_dir=Path(shared).resolve() if shared else None,
            cloud_run_job=os.environ.get("RELEASE_ME_CLOUD_RUN_JOB", "").strip(),
            upload_bucket=os.environ.get("RELEASE_ME_UPLOAD_BUCKET", "").strip(),
            firestore_project=os.environ.get("RELEASE_ME_FIRESTORE_PROJECT", "").strip(),
            firestore_database=os.environ.get("RELEASE_ME_FIRESTORE_DATABASE", "").strip() or "(default)",
            scheduler_account=os.environ.get("RELEASE_ME_SCHEDULER_ACCOUNT", "").strip(),
            max_upload_bytes=int(os.environ.get("RELEASE_ME_MAX_UPLOAD_MB", "16384")) * 1024 * 1024,
            max_duration_s=float(os.environ.get("RELEASE_ME_MAX_DURATION_MINUTES", "180")) * 60,
            min_bitrate_mbps=float(os.environ.get("RELEASE_ME_MIN_BITRATE_MBPS", "8")),
            recommended_bitrate_mbps=float(os.environ.get("RELEASE_ME_RECOMMENDED_BITRATE_MBPS", "10")),
            scene_threshold=float(os.environ.get("RELEASE_ME_SCENE_THRESHOLD", "0.15")),
            price_pence=int(os.environ.get("RELEASE_ME_PRICE_PENCE", "50")),
            price_minutes=int(os.environ.get("RELEASE_ME_PRICE_MINUTES", "1")),
            fact_price_pence=int(os.environ.get("RELEASE_ME_FACT_PRICE_PENCE", "25")),
            currency=os.environ.get("RELEASE_ME_CURRENCY", "gbp"),
            billing_mode=os.environ.get("RELEASE_ME_BILLING_MODE", "stub"),
            testers=frozenset(email.strip().casefold() for email in os.environ.get("RELEASE_ME_TESTERS", "").split(",")
                              if email.strip()),
            provider_set=os.environ.get("RELEASE_ME_PROVIDER_SET", "mock"),
            allow_public_figure_recognition=_env_bool(
                "RELEASE_ME_ALLOW_PUBLIC_FIGURE_RECOGNITION", True
            ),
            budget_usd_per_45_min=float(os.environ.get("RELEASE_ME_BUDGET_USD_PER_45_MIN", "6.00")),
            face_model_dir=(
                Path(os.environ["RELEASE_ME_FACE_MODEL_DIR"]).resolve()
                if os.environ.get("RELEASE_ME_FACE_MODEL_DIR") else None
            ),
            music_vendor=os.environ.get("RELEASE_ME_MUSIC_VENDOR", "mock"),
            delete_source_after_processing=_env_bool(
                "RELEASE_ME_DELETE_SOURCE_AFTER_PROCESSING", True
            ),
            keep_proxy=_env_bool("RELEASE_ME_KEEP_PROXY", True),
            proxy_height=int(os.environ.get("RELEASE_ME_PROXY_HEIGHT", "480")),
            auth_mode=os.environ.get("RELEASE_ME_AUTH_MODE", "oidc"),
            base_url=os.environ.get("RELEASE_ME_BASE_URL", "http://localhost:8000").rstrip("/"),
            google_client_id=os.environ.get("RELEASE_ME_GOOGLE_CLIENT_ID", ""),
            microsoft_client_id=os.environ.get("RELEASE_ME_MICROSOFT_CLIENT_ID", ""),
            free_test_minutes=int(os.environ.get("RELEASE_ME_FREE_TEST_MINUTES", "10")),
            scans_at_once=max(1, int(os.environ.get("RELEASE_ME_SCANS_AT_ONCE", "1"))),
            min_free_bytes=int(os.environ.get("RELEASE_ME_MIN_FREE_GB", "10")) * 1024**3,
            legal_name=os.environ.get("RELEASE_ME_LEGAL_NAME", "").strip(),
            legal_address=os.environ.get("RELEASE_ME_LEGAL_ADDRESS", "").strip(),
            legal_email=os.environ.get("RELEASE_ME_LEGAL_EMAIL", "").strip(),
            legal_company_number=os.environ.get("RELEASE_ME_LEGAL_COMPANY_NUMBER", "").strip(),
            legal_vat_number=os.environ.get("RELEASE_ME_LEGAL_VAT_NUMBER", "").strip(),
            legal_ico_number=os.environ.get("RELEASE_ME_LEGAL_ICO_NUMBER", "").strip(),
            legal_approved=_env_bool("RELEASE_ME_LEGAL_APPROVED", False),
            session_secret=os.environ.get("RELEASE_ME_SESSION_SECRET", ""),
            google_client_secret=os.environ.get("RELEASE_ME_GOOGLE_CLIENT_SECRET", ""),
            microsoft_client_secret=os.environ.get("RELEASE_ME_MICROSOFT_CLIENT_SECRET", ""),
        )
