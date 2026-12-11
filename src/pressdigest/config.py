"""Configuration loading and validation.

Settings live in a YAML file (default ``config.yaml``). Secrets never go in
that file: the Anthropic API key is read from the environment, and the site
password hash and session secret are stored under the data directory.
"""

from __future__ import annotations

import re
from datetime import time
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

DEFAULT_CONFIG_PATH = Path("config.yaml")

THEMES: tuple[str, ...] = (
    "Commissions and Greenlights",
    "Deals and Acquisitions",
    "People and Appointments",
    "Streaming and Platforms",
    "Film",
    "Unscripted and Factual",
    "Business and Markets",
    "Awards and Festivals",
    "Other",
)


class SourceConfig(BaseModel):
    """One publication."""

    key: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    name: str
    enabled: bool = True
    # "full": fetch and summarise each article. "headlines": list feed items only.
    mode: Literal["full", "headlines"] = "full"
    # How to find the day's stories:
    #   auto: use the feed the site advertises on its homepage (standard RSS/Atom autodiscovery)
    #   feed: use feed_url
    #   page: scan listing_url for links matching link_pattern
    discovery: Literal["auto", "feed", "page"] = "auto"
    feed_url: str | None = None
    # For discovery: page. A listing page and a regex that article links match.
    listing_url: str | None = None
    link_pattern: str | None = None
    homepage: str
    login_url: str | None = None
    # Article links outside these domains are ignored (protects against
    # following arbitrary links). Subdomains are included automatically.
    allowed_domains: list[str]
    # Fewer extracted words than this is treated as a preview, not the full article.
    min_words: int = 150
    # Phrases that indicate a sign-in wall or paywall on the page.
    paywall_phrases: list[str] = Field(default_factory=list)
    max_articles_per_run: int = 40

    @model_validator(mode="after")
    def _check_discovery(self) -> SourceConfig:
        if self.discovery == "feed" and not self.feed_url:
            raise ValueError(f"source '{self.key}': discovery 'feed' needs feed_url")
        if self.discovery == "page":
            if not (self.listing_url and self.link_pattern):
                raise ValueError(
                    f"source '{self.key}': discovery 'page' needs listing_url and link_pattern"
                )
            re.compile(self.link_pattern)
        return self

    @field_validator("allowed_domains")
    @classmethod
    def _lower_domains(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("allowed_domains must not be empty")
        return [d.lower().lstrip(".") for d in value]


class ScheduleConfig(BaseModel):
    run_time: time = time(6, 30)
    timezone: str = "Europe/London"

    @field_validator("timezone")
    @classmethod
    def _valid_tz(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"unknown timezone: {value}") from exc
        return value

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


class BrowserConfig(BaseModel):
    headless: bool = True
    # Seconds to wait between page loads, so the app reads at a steady, modest pace.
    delay_seconds: float = Field(default=8.0, ge=2.0)
    page_timeout_seconds: float = 45.0
    # Optional path to a Chromium binary; leave empty to use Playwright's own.
    executable_path: str | None = None


class AIConfig(BaseModel):
    model: str = "claude-opus-5-5"
    effort: Literal["low", "medium", "high"] = "medium"
    max_input_chars: int = 60_000
    top_stories: int = Field(default=5, ge=1, le=10)


class SiteConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8080
    # True when served over HTTPS (for example behind Cloudflare Tunnel).
    secure_cookies: bool = True
    session_hours: int = Field(default=720, ge=1)
    title: str = "Press Digest"


class AdminConfig(BaseModel):
    """The operator's control page. Always bound to this machine only."""

    enabled: bool = True
    port: int = 8081


class AlertsConfig(BaseModel):
    """Email alerts sent by ``pressdigest watchdog`` (run hourly, separate from the server)."""

    enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 587
    # "starttls" (usually port 587) or "ssl" (usually port 465).
    security: Literal["starttls", "ssl"] = "starttls"
    username: str = ""
    from_address: str = ""
    to: list[str] = Field(default_factory=list)
    # Alert when today's digest has not finished this many hours after run time.
    late_hours: float = Field(default=3.0, gt=0)
    # Alert when the scheduler has not checked in for this many minutes.
    heartbeat_minutes: int = Field(default=15, ge=5)
    # Repeat an unresolved alert after this many hours.
    remind_hours: float = Field(default=24.0, gt=0)

    @model_validator(mode="after")
    def _complete_when_enabled(self) -> AlertsConfig:
        if self.enabled and not (self.smtp_host and self.from_address and self.to):
            raise ValueError("alerts.enabled needs smtp_host, from_address and to")
        return self


class Settings(BaseModel):
    data_dir: Path = Path("data")
    schedule: ScheduleConfig = ScheduleConfig()
    browser: BrowserConfig = BrowserConfig()
    ai: AIConfig = AIConfig()
    site: SiteConfig = SiteConfig()
    admin: AdminConfig = AdminConfig()
    alerts: AlertsConfig = AlertsConfig()
    sources: list[SourceConfig]

    @model_validator(mode="after")
    def _unique_keys(self) -> Settings:
        keys = [s.key for s in self.sources]
        duplicates = {k for k in keys if keys.count(k) > 1}
        if duplicates:
            raise ValueError(f"duplicate source keys: {sorted(duplicates)}")
        return self

    @property
    def db_path(self) -> Path:
        return self.data_dir / "pressdigest.sqlite3"

    @property
    def profile_dir(self) -> Path:
        return self.data_dir / "browser-profile"

    def enabled_sources(self) -> list[SourceConfig]:
        return [s for s in self.sources if s.enabled]

    def source(self, key: str) -> SourceConfig | None:
        return next((s for s in self.sources if s.key == key), None)


def load_settings(path: Path = DEFAULT_CONFIG_PATH) -> Settings:
    """Load and validate settings from a YAML file."""
    if not path.exists():
        raise FileNotFoundError(
            f"{path} not found. Copy config.example.yaml to {path} and edit it."
        )
    with path.open(encoding="utf-8") as handle:
        raw = yaml.safe_load(handle) or {}
    settings = Settings.model_validate(raw)
    if not settings.data_dir.is_absolute():
        settings.data_dir = (path.parent / settings.data_dir).resolve()
    return settings
