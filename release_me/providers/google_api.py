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
import random
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from typing import Any
from urllib.parse import quote

API_KEY_ENV = "RELEASE_ME_GOOGLE_API_KEY"
PROJECT_ENV = "RELEASE_ME_GOOGLE_PROJECT"  # the Google Cloud project id, part of the European addresses
# Where programme material goes. The product owner's rule is that it stays in Europe. Google reads text in the EU
# (https://docs.cloud.google.com/vision/docs/ocr); logo, landmark, web and object detection are offered only
# globally (the EU address answers "not supported in regional endpoints", tried 24 December 2026).
GLOBAL_VISION_URL = "https://vision.googleapis.com/v1/images:annotate"
EU_VISION_URL = "https://eu-vision.googleapis.com/v1/projects/{project}/locations/eu/images:annotate"
EU_VISION_FEATURES = frozenset({"TEXT_DETECTION", "DOCUMENT_TEXT_DETECTION"})
KEY_HEADER = "X-Goog-Api-Key"
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
ERROR_TEXT_LIMIT = 300
RATE_LIMITED = 429
RATE_LIMIT_ATTEMPTS = 8
MAX_WAIT_S = 20.0
PARALLEL_CALLS = 6  # calls in flight at once; a rate-limit reply is retried with backoff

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


def in_parallel(call: Callable[[dict[str, Any]], dict[str, Any]], payloads: Iterable[dict[str, Any]],
                workers: int | None = None) -> Iterator[dict[str, Any] | GoogleApiError]:
    """``call`` on each payload, a few at once, giving the replies (or errors) in the order of the payloads.

    ``payloads`` is read only as calls are made, so a long programme is never all in memory.
    """
    def attempt(payload: dict[str, Any]) -> dict[str, Any] | GoogleApiError:
        try:
            return call(payload)
        except GoogleApiError as exc:
            return exc

    workers = workers or PARALLEL_CALLS
    source = iter(payloads)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        waiting = deque(pool.submit(attempt, p) for p in islice(source, workers * 2))
        while waiting:
            done = waiting.popleft().result()
            for payload in islice(source, 1):
                waiting.append(pool.submit(attempt, payload))
            yield done


class GoogleApiClient:
    source = "Google Cloud Vision"  # named in each finding's evidence
    logo_measure = "best score"
    place_measure = "best match"

    def __init__(self, api_key: str = "", *, token: Callable[[], str] | None = None, project: str = "",
                 transport: Transport = urllib_transport, timeout_s: float = 90.0, max_attempts: int = 4,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        """Signs each call with ``token()`` (a server account) when given, and otherwise with ``api_key``."""
        if token is None and not api_key.strip():
            raise GoogleApiError(f"{API_KEY_ENV} is empty")
        self._api_key = api_key.strip()
        self._token = token
        self.project = project.strip()
        self._transport = transport
        self._timeout_s = timeout_s
        self._max_attempts = max_attempts
        self._sleep = sleep

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, env_name: str = API_KEY_ENV,
                 **kwargs: Any) -> GoogleApiClient:
        source = os.environ if env is None else env
        key = source.get(env_name, "")
        kwargs.setdefault("project", source.get(PROJECT_ENV, ""))
        if not key.strip():
            raise GoogleApiError(
                f"{env_name} is not set. Create a restricted API key in the Google Cloud project "
                "and provide it through the environment (see docs/GOOGLE.md).")
        return cls(key, **kwargs)

    def post_many(self, url: str, payloads: Iterable[dict[str, Any]], workers: int | None = None
                  ) -> Iterator[dict[str, Any] | GoogleApiError]:
        """The reply (or the error) for each payload, in order, with a few calls in flight at once."""
        return in_parallel(lambda payload: self.post_json(url, payload), payloads, workers)

    def __repr__(self) -> str:  # never reveal the key, even in a debugger or a log line
        return "GoogleApiClient(credentials=<hidden>)"

    def vision_url(self, feature: str) -> str:
        """The Vision address for one feature: in the EU wherever Google offers it."""
        if feature not in EU_VISION_FEATURES:
            return GLOBAL_VISION_URL
        if not self.project:
            raise GoogleApiError(f"{PROJECT_ENV} is not set, so text cannot be read in Europe")
        return EU_VISION_URL.format(project=quote(self.project, safe=""))

    def _headers(self) -> dict[str, str]:
        signed = {"Authorization": f"Bearer {self._token()}"} if self._token else {KEY_HEADER: self._api_key}
        return {"Content-Type": "application/json", **signed}

    def post_json(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        """POST ``payload``; retry rate limits and server errors with backoff; raise on anything else."""
        body = json.dumps(payload).encode()
        for attempt in range(1, max(self._max_attempts, RATE_LIMIT_ATTEMPTS) + 1):
            # Signed afresh each time: a server account's token can expire while we wait out a rate limit.
            status, reply = self._transport(url, self._headers(), body, self._timeout_s)
            if status == 200:
                try:
                    return json.loads(reply)
                except ValueError:
                    raise GoogleApiError("Google returned a reply that is not JSON") from None
            # A rate limit clears by itself within a minute (quotas are per minute), so it is worth more
            # patience than a server error: a frame given up on is a frame not checked.
            attempts = max(self._max_attempts, RATE_LIMIT_ATTEMPTS) if status == RATE_LIMITED else self._max_attempts
            if status in RETRY_STATUSES and attempt < attempts:
                spread = 1 + random.random() / 4 if status == RATE_LIMITED and attempt > 2 else 1  # not all at once
                self._sleep(min(MAX_WAIT_S, 2.0 ** attempt) * spread)
                continue
            raise GoogleApiError(f"Google returned HTTP {status} ({_google_message(reply)})")
        raise AssertionError("unreachable")  # pragma: no cover
