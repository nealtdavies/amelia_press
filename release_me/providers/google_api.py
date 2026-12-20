"""Shared access to Google Cloud REST APIs with an API key.

Facts this module relies on, each checked against the live service with the project's own
restricted key (the recorded replies are in ``tests/fixtures``), not assumed:

* The key travels in the ``X-Goog-Api-Key`` header, never in the URL, so it cannot end up in a
  proxy log, an error message or a stack trace that quotes the URL.
* A success is HTTP 200 with a JSON body; a failure is a JSON body ``{"error": {"code",
  "message", "status"}}``. The message is Google's own and never contains the key.

The key is read from the environment variable below. It is deliberately not part of
``config.Settings``: a settings object is easy to print or log, a key must never be.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

API_KEY_ENV = "RELEASE_ME_GOOGLE_API_KEY"
KEY_HEADER = "X-Goog-Api-Key"
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
ERROR_TEXT_LIMIT = 300

# (url, headers, body, timeout_s) -> (http status, response body)
Transport = Callable[[str, dict[str, str], bytes, float], tuple[int, bytes]]


class GoogleApiError(RuntimeError):
    """A Google call failed. The message is safe to show: it never contains the key."""


def urllib_transport(url: str, headers: dict[str, str], body: bytes, timeout: float) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - https URLs only
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GoogleApiError(f"network error calling Google ({type(exc).__name__})") from None


def _google_message(body: bytes) -> str:
    try:
        error = json.loads(body).get("error", {})
        text = f"{error.get('status', '')}: {error.get('message', '')}".strip(": ")
    except (ValueError, AttributeError):
        text = ""
    return (text or "no error detail returned")[:ERROR_TEXT_LIMIT]


class GoogleApiClient:
    def __init__(self, api_key: str, *, transport: Transport = urllib_transport, timeout_s: float = 90.0,
                 max_attempts: int = 4, sleep: Callable[[float], None] = time.sleep) -> None:
        if not api_key.strip():
            raise GoogleApiError(f"{API_KEY_ENV} is empty")
        self._api_key = api_key.strip()
        self._transport = transport
        self._timeout_s = timeout_s
        self._max_attempts = max_attempts
        self._sleep = sleep

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, **kwargs: Any) -> "GoogleApiClient":
        key = (os.environ if env is None else env).get(API_KEY_ENV, "")
        if not key.strip():
            raise GoogleApiError(
                f"{API_KEY_ENV} is not set. Create a restricted API key in the Google Cloud project "
                "and provide it through the environment (see docs/GOOGLE.md).")
        return cls(key, **kwargs)

    def __repr__(self) -> str:  # never reveal the key, even in a debugger or a log line
        return "GoogleApiClient(api_key=<hidden>)"

    def post_json(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        """POST ``payload``; retry rate limits and server errors with backoff; raise on anything else."""
        body = json.dumps(payload).encode()
        headers = {"Content-Type": "application/json", KEY_HEADER: self._api_key}
        for attempt in range(1, self._max_attempts + 1):
            status, reply = self._transport(url, headers, body, self._timeout_s)
            if status == 200:
                try:
                    return json.loads(reply)
                except ValueError:
                    raise GoogleApiError("Google returned a reply that is not JSON") from None
            if status in RETRY_STATUSES and attempt < self._max_attempts:
                self._sleep(2.0 ** attempt)
                continue
            raise GoogleApiError(f"Google returned HTTP {status} ({_google_message(reply)})")
        raise AssertionError("unreachable")  # pragma: no cover
