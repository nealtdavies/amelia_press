"""The connection to Gemini, Google's AI model, on Vertex AI: fact checking and the picture check use it.

There are two ways in:

* ``RELEASE_ME_GOOGLE_AI=eu``: Google's EU multi-region, signed in as the account the server runs as
  (https://docs.cloud.google.com/vertex-ai/generative-ai/docs/learn/locations and
  https://docs.cloud.google.com/docs/authentication/application-default-credentials). No key file is needed.
* A test key in ``RELEASE_ME_VERTEX_API_KEY``. Google accepts a key on its global address only, so material may
  be processed outside Europe: it is for testing on one computer and is refused on a live (https) server.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from .google_api import PROJECT_ENV, GoogleApiClient, GoogleApiError

GOOGLE_AI_ENV = "RELEASE_ME_GOOGLE_AI"
VERTEX_KEY_ENV = "RELEASE_ME_VERTEX_API_KEY"
DEFAULT_MODEL = "gemini-4-hydrogen"
GLOBAL_URL = "https://aiplatform.googleapis.com/v1/publishers/google/models/{model}:generateContent"
EU_URL = ("https://aiplatform.eu.rep.googleapis.com/v1/projects/{project}/locations/eu/publishers/google/"
          "models/{model}:generateContent")
CLOUD_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
TEST_KEY_NOTICE = ("Google's AI model was used with a test key on its global service, which may process material "
                   "outside Europe.")


def require_testing(setting: str) -> None:
    """Refuse, on a live server, a setting that sends material outside Europe."""
    if os.environ.get("RELEASE_ME_BASE_URL", "").strip().lower().startswith("https://"):
        raise GoogleApiError(f"{setting} sends material outside Europe and is for testing on one computer only. "
                             f"On a live server use {GOOGLE_AI_ENV}=eu.")


def model_url(model: str, project: str, in_europe: bool) -> str:
    return EU_URL.format(project=quote(project, safe=""), model=model) if in_europe else GLOBAL_URL.format(model=model)


def server_account_token() -> Callable[[], str]:
    """A source of access tokens for the account this server runs as (Application Default Credentials)."""
    try:
        import google.auth
        from google.auth.exceptions import GoogleAuthError
        from google.auth.transport.requests import Request

        credentials, _ = google.auth.default(scopes=[CLOUD_SCOPE])
    except ImportError:
        raise GoogleApiError("Google's AI model needs the 'google' extra: pip install .[google]") from None
    except GoogleAuthError:
        raise GoogleApiError("This server has no Google account to sign in as, so Google's AI model "
                             "cannot be used") from None
    lock = threading.Lock()

    def token() -> str:
        with lock:
            try:
                if not credentials.valid:
                    credentials.refresh(Request())
            except GoogleAuthError:
                raise GoogleApiError("Google did not accept the server's account") from None
            return str(credentials.token)
    return token


@dataclass(frozen=True)
class Connection:
    client: GoogleApiClient
    in_europe: bool

    def url(self, model: str) -> str:
        return model_url(model, self.client.project, self.in_europe)


def connect_from_env(timeout_s: float = 180.0) -> Connection | None:
    """The way to Gemini that the settings ask for, or ``None`` when neither is set up."""
    wanted = os.environ.get(GOOGLE_AI_ENV, "").strip().lower()
    if wanted not in ("", "eu"):
        raise GoogleApiError(f"{GOOGLE_AI_ENV} must be 'eu' or left empty")
    if wanted == "eu":
        project = os.environ.get(PROJECT_ENV, "").strip()
        if not project:
            raise GoogleApiError(f"{PROJECT_ENV} is not set")
        client = GoogleApiClient(token=server_account_token(), project=project, timeout_s=timeout_s)
        return Connection(client, in_europe=True)
    if not os.environ.get(VERTEX_KEY_ENV, "").strip():
        return None
    require_testing(VERTEX_KEY_ENV)
    return Connection(GoogleApiClient.from_env(env_name=VERTEX_KEY_ENV, timeout_s=timeout_s), in_europe=False)


def reply_parts(reply: dict[str, Any]) -> list[str]:
    """The text of each part of the first answer. The model's thoughts are left out."""
    candidates = reply.get("candidates") or []
    if not candidates:
        reason = (reply.get("promptFeedback") or {}).get("blockReason", "no answer returned")
        raise GoogleApiError(f"Gemini gave no answer ({reason})")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    return ["" if p.get("thought") else str(p.get("text", "")) for p in parts]


@dataclass
class Usage:
    """What Google reported using, so the report shows the real cost and not an estimate."""

    input_tokens: int = 0
    output_tokens: int = 0
    searches: int = 0

    def add(self, reply: dict[str, Any]) -> None:
        meta = reply.get("usageMetadata") or {}
        self.input_tokens += int(meta.get("promptTokenCount", 0)) + int(meta.get("toolUsePromptTokenCount", 0))
        self.output_tokens += int(meta.get("candidatesTokenCount", 0)) + int(meta.get("thoughtsTokenCount", 0))
        for candidate in reply.get("candidates", []):
            # Google bills each different, non-empty query (https://ai.google.dev/gemini-api/docs/google-search,
            # "Counting billed search queries"). Its reply may leave some out, so this can fall short of the bill.
            queries = (candidate.get("groundingMetadata") or {}).get("webSearchQueries", [])
            self.searches += len({q.strip() for q in queries if q.strip()})
