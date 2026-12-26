"""A stand-in for Google's storage that keeps to the published upload protocol (see upload_bucket.py).

Finished files are written into the folder the service sees as the mounted bucket.
"""

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

LONDON = {"location": "EUROPE-WEST2", "softDeletePolicy": {"retentionDurationSeconds": "0"},
          "iamConfiguration": {"publicAccessPrevention": "enforced"}}


class FakeBucket:
    def __init__(self, folder: Path, *, settings: dict | None = None, base: str = "https://storage.example") -> None:
        self.folder = folder
        self.settings = LONDON if settings is None else settings
        self.base = base
        self.sessions: dict[str, dict] = {}
        self.calls: list[tuple[str, str, dict[str, str]]] = []

    def __call__(self, method: str, url: str, headers: dict[str, str], body: bytes | None):
        self.calls.append((method, url, headers))
        parts = urlsplit(url)
        if parts.path.startswith("/session/"):
            return self._session(method, parts.path.removeprefix("/session/"), headers, body or b"")
        assert headers["Authorization"] == "Bearer test-token"
        if method == "POST" and parts.path.startswith("/upload/storage/v1/b/"):
            key = str(len(self.sessions) + 1)
            self.sessions[key] = {"name": parse_qs(parts.query)["name"][0], "data": bytearray(), "cancelled": False,
                                  "size": int(headers["X-Upload-Content-Length"]), "origin": headers["Origin"]}
            return 200, {"location": f"{self.base}/session/{key}"}, b""
        if method == "GET" and "/o/" in parts.path:
            file = self.folder / unquote(parts.path.split("/o/")[1])
            if not file.is_file():
                return 404, {}, b'{"error": {"message": "No such object"}}'
            return 200, {}, json.dumps({"size": str(file.stat().st_size)}).encode()
        if method == "GET":
            return 200, {}, json.dumps(self.settings).encode()
        raise AssertionError(f"unexpected call {method} {url}")

    def _session(self, method: str, key: str, headers: dict[str, str], body: bytes):
        session = self.sessions.get(key)
        if session is None or session["cancelled"]:
            return 404, {}, b""
        if method == "DELETE":
            session["cancelled"] = True
            return 499, {}, b""
        data: bytearray = session["data"]
        content_range = headers.get("Content-Range", "")
        if not content_range.startswith("bytes */"):  # bytes arriving, as from a browser
            found = re.fullmatch(r"bytes (\d+)-\d+/\d+", content_range)
            assert int(found.group(1) if found else 0) == len(data), "sent from the wrong place"
            data.extend(body)
        if len(data) >= session["size"]:
            file = self.folder / session["name"]
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(bytes(data))
            return 200, {}, b"{}"
        return 308, ({"range": f"bytes=0-{len(data) - 1}"} if data else {}), b""

    def arrive(self, url: str, data: bytes) -> int:
        """The browser sends some of a file to its session, starting where the session has got to."""
        key = url.rsplit("/", 1)[1]
        session = self.sessions[key]
        had = len(session["data"])
        total = session["size"]
        headers = {"Content-Range": f"bytes {had}-{total - 1}/{total}"} if had else {}
        return self._session("PUT", key, headers, data)[0]
