"""Starting a scan on a computer of its own (a Cloud Run job) and finding out how it ended.

Facts this module relies on, each from Google's own publications (read 26 December 2026):

* A job is started with ``POST https://run.googleapis.com/v2/projects/{p}/locations/{l}/jobs/{j}:run``, and
  ``overrides.containerOverrides[].env`` sets variables for that one run
  (https://docs.cloud.google.com/run/docs/execute/jobs and the API description,
  https://run.googleapis.com/$discovery/rest?version=v2).
* The reply is a long-running operation whose ``metadata`` is the execution that was started (the API description, and
  ``run_job`` in Google's Python library, ``google/cloud/run_v2/services/jobs/client.py``).
* An execution that has ended has ``completionTime``, and ``succeededCount`` counts its tasks that succeeded (the API
  description, ``GoogleCloudRunV2Execution``).

Starting a run costs money, so a start is repeated only when Google says it turned the request away.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from enum import Enum
from typing import Any

API = "https://run.googleapis.com/v2"
SCAN_ID_ENV = "RELEASE_ME_SCAN_ID"  # tells the computer which job to scan
JOB_NAME = re.compile(r"projects/[a-z0-9-]+/locations/[a-z0-9-]+/jobs/[a-z0-9-]+")
TURNED_AWAY = frozenset({429, 503})  # the request was not acted on
START_ATTEMPTS = 5
TIMEOUT_S = 60.0

# (method, url, headers, body or None) -> (http status, response body)
Send = Callable[[str, str, dict[str, str], bytes | None], tuple[int, bytes]]


class CloudRunError(RuntimeError):
    """Cloud Run could not be asked, or refused."""


class Outcome(str, Enum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


def urllib_send(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:  # noqa: S310 - https URLs only
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise CloudRunError(f"network error calling Cloud Run ({type(exc).__name__})") from None


class CloudRunJob:
    def __init__(self, name: str, token: Callable[[], str], *, send: Send = urllib_send,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        """``name`` is ``projects/…/locations/…/jobs/…``; ``token`` gives access tokens for the server's account."""
        if not JOB_NAME.fullmatch(name):
            raise CloudRunError("RELEASE_ME_CLOUD_RUN_JOB must look like projects/…/locations/…/jobs/…")
        self.name = name
        self._token = token
        self._send = send
        self._sleep = sleep

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        headers = {"Authorization": f"Bearer {self._token()}", "Content-Type": "application/json"}
        data = None if body is None else json.dumps(body).encode()
        status, raw = self._send(method, f"{API}/{path}", headers, data)
        try:
            reply = json.loads(raw)
        except ValueError:
            reply = {}
        return status, reply if isinstance(reply, dict) else {}

    @staticmethod
    def _refusal(status: int, reply: dict[str, Any]) -> CloudRunError:
        message = str((reply.get("error") or {}).get("message", "no detail returned"))[:300]
        return CloudRunError(f"Cloud Run answered {status}: {message}")

    def start(self, scan_id: str) -> str:
        """Start a computer for one scan and give the name of the execution."""
        body = {"overrides": {"containerOverrides": [{"env": [{"name": SCAN_ID_ENV, "value": scan_id}]}]}}
        for attempt in range(1, START_ATTEMPTS + 1):
            status, reply = self._call("POST", f"{self.name}:run", body)
            if status == 200:
                execution = str((reply.get("metadata") or {}).get("name", ""))
                # Google may write the project as its number rather than its id, so compare from the location on.
                ours = self.name[self.name.index("/locations/"):] + "/executions/"
                if not (execution.startswith("projects/") and ours in execution):
                    raise CloudRunError("Cloud Run started the job but did not say which execution it is")
                return execution
            if status not in TURNED_AWAY or attempt == START_ATTEMPTS:
                break
            self._sleep(2.0 ** attempt)
        raise self._refusal(status, reply)

    def outcome(self, execution: str) -> Outcome:
        status, reply = self._call("GET", execution)
        if status == 404:  # it has been deleted, so it will never report
            return Outcome.FAILED
        if status != 200:
            raise self._refusal(status, reply)
        if not reply.get("completionTime"):
            return Outcome.RUNNING
        return Outcome.SUCCEEDED if int(reply.get("succeededCount", 0)) >= 1 else Outcome.FAILED
