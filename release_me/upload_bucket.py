"""The Google Cloud Storage bucket that browsers send programmes straight to.

A server on Cloud Run takes no request over 32 MiB (https://docs.cloud.google.com/run/quotas), so a programme cannot
come through the website. Instead the server opens a *resumable upload* for one named file and hands the browser its
address; the browser sends the file to Google, and carries on where it stopped after a dropped connection.

Facts this module relies on, each from Google's own publications (read 26 December 2026):

* An upload is opened with ``POST …/upload/storage/v1/b/{bucket}/o?uploadType=resumable&name=…``. The reply's
  ``Location`` is the *session URI*; ``X-Upload-Content-Length`` states the size, and an ``Origin`` header is sent
  when a browser on another site will use it
  (https://docs.cloud.google.com/storage/docs/performing-resumable-uploads and
  https://docs.cloud.google.com/storage/docs/json_api/v1/how-tos/resumable-upload).
* The session URI needs no other sign-in, so it is only ever given to the company that asked, over HTTPS. It lasts a
  week and ``DELETE`` cancels it, answering 499
  (https://docs.cloud.google.com/storage/docs/resumable-uploads).
* ``PUT`` with ``Content-Range: bytes */SIZE`` asks how far an upload got: 200 or 201 means complete; 308 means not,
  with ``Range: bytes=0-N`` once anything is stored.
* The JSON API always answers cross-origin requests (https://docs.cloud.google.com/storage/docs/cross-origin).
* A bucket's ``location``, ``softDeletePolicy``, ``versioning``, ``retentionPolicy`` and ``iamConfiguration`` are in
  its description (https://docs.cloud.google.com/storage/docs/json_api/v1/buckets).

``check`` is run when the server starts: the legal pages say footage is held in London and really deleted, and a
bucket that would not keep those promises is refused.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

API = "https://storage.googleapis.com"
REGION = "europe-west2"  # London
BUCKET_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]")
FILE_TYPE = "application/octet-stream"  # the browser must send the same, whatever it thinks the file is
TIMEOUT_S = 60.0
_STORED = re.compile(r"bytes=0-(\d+)")

# (method, url, headers, body or None) -> (http status, reply headers with lower-case names, reply body)
Send = Callable[[str, str, dict[str, str], bytes | None], tuple[int, dict[str, str], bytes]]


class BucketError(RuntimeError):
    """The bucket could not be asked, refused, or is not set up as the service needs."""


def urllib_send(method: str, url: str, headers: dict[str, str],
                body: bytes | None) -> tuple[int, dict[str, str], bytes]:
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:  # noqa: S310 - our API or its own URIs
            return response.status, {k.lower(): v for k, v in response.headers.items()}, response.read()
    except urllib.error.HTTPError as exc:  # includes 308, which carries no Location here and so is not followed
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise BucketError(f"network error calling Cloud Storage ({type(exc).__name__})") from None


def _object(body: bytes) -> dict[str, Any]:
    try:
        reply = json.loads(body)
    except ValueError:
        return {}
    return reply if isinstance(reply, dict) else {}


def _refusal(doing: str, status: int, body: bytes) -> BucketError:
    message = str((_object(body).get("error") or {}).get("message", "no detail returned"))[:300]
    return BucketError(f"Cloud Storage answered {status} when {doing}: {message}")


class UploadBucket:
    def __init__(self, name: str, token: Callable[[], str], *, send: Send | None = None) -> None:
        """``token`` gives access tokens for the server's account."""
        if not BUCKET_NAME.fullmatch(name):
            raise BucketError("RELEASE_ME_UPLOAD_BUCKET must be a bucket's name, without gs://")
        self.name = name
        self._token = token
        self._send = send or urllib_send

    def _call(self, method: str, path: str, headers: dict[str, str] | None = None,
              body: bytes | None = None) -> tuple[int, dict[str, str], bytes]:
        signed = {"Authorization": f"Bearer {self._token()}", **(headers or {})}
        return self._send(method, f"{API}/{path}", signed, body)

    def check(self) -> None:
        """Raise unless the bucket is in London, closed to the public, and really deletes what is deleted."""
        status, _, body = self._call("GET", f"storage/v1/b/{self.name}")
        if status != 200:
            raise _refusal("reading the bucket's settings", status, body)
        bucket = _object(body)
        wrong = []
        if str(bucket.get("location", "")).lower() != REGION:
            wrong.append(f"it is not in London ({REGION})")
        if int((bucket.get("softDeletePolicy") or {}).get("retentionDurationSeconds", 0)) != 0:
            wrong.append("soft delete is on, so deleted footage would be kept")
        if (bucket.get("versioning") or {}).get("enabled"):
            wrong.append("object versioning is on, so deleted footage would be kept")
        if bucket.get("retentionPolicy"):
            wrong.append("a retention policy stops footage being deleted")
        if (bucket.get("iamConfiguration") or {}).get("publicAccessPrevention") != "enforced":
            wrong.append("public access prevention is not enforced")
        if wrong:
            raise BucketError(f"The bucket {self.name} cannot be used: {'; '.join(wrong)}.")

    def start(self, object_name: str, size: int, origin: str) -> str:
        """Open an upload of exactly ``size`` bytes to a file that does not yet exist. Gives the session URI."""
        query = urllib.parse.urlencode({"uploadType": "resumable", "name": object_name, "ifGenerationMatch": "0"})
        status, headers, body = self._call(
            "POST", f"upload/storage/v1/b/{self.name}/o?{query}",
            {"Origin": origin, "Content-Type": "application/json; charset=UTF-8",
             "X-Upload-Content-Type": FILE_TYPE, "X-Upload-Content-Length": str(size)}, b"{}")
        if status != 200 or not headers.get("location"):
            raise _refusal("opening an upload", status, body)
        return headers["location"]

    def received(self, session: str, size: int) -> int | None:
        """How many bytes of an upload Google holds (``size`` when complete), or ``None`` if the session is over."""
        status, headers, body = self._send("PUT", session, {"Content-Range": f"bytes */{size}"}, b"")
        if status in (200, 201):
            return size
        if status == 308:
            stored = _STORED.fullmatch(headers.get("range", ""))
            return int(stored.group(1)) + 1 if stored else 0
        if 400 <= status < 500 and status != 429:
            return None
        raise _refusal("asking how far an upload got", status, body)

    def cancel(self, session: str) -> None:
        """End an upload and drop what it holds. One that is already over is left as it is."""
        status, _, body = self._send("DELETE", session, {}, b"")
        if status >= 500 or status == 429:
            raise _refusal("cancelling an upload", status, body)

    def size_of(self, object_name: str) -> int | None:
        """The size of a finished file, or ``None`` when there is no such file."""
        status, _, body = self._call("GET", f"storage/v1/b/{self.name}/o/{urllib.parse.quote(object_name, safe='')}")
        if status == 404:
            return None
        if status != 200:
            raise _refusal("looking for an uploaded file", status, body)
        return int(_object(body).get("size", -1))
