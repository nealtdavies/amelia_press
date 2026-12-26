"""Sending big files within Cloud Run's limit on a reply.

Cloud Run refuses a reply over 32 MiB unless it is streamed without saying its length first
(https://docs.cloud.google.com/run/quotas). A video player asks for parts of a file (HTTP Range requests), and a server
may answer with a shorter part than was asked for, saying which it is: the player then asks for the rest
(RFC 9110 section 15.3.7). So parts are kept small, and a whole file is streamed.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from fastapi.responses import Response, StreamingResponse

PART_BYTES = 4 * 1024 * 1024  # the most sent in answer to one Range request
CHUNK_BYTES = 1024 * 1024
_ONE_RANGE = re.compile(r"bytes=(\d*)-(\d*)")


def _chunks(path: Path) -> Iterator[bytes]:
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK_BYTES):
            yield chunk


def _wanted(header: str, size: int) -> tuple[int, int] | None:
    """The first and last byte asked for, or ``None`` for a header this does not read: the whole file is then sent,
    as RFC 9110 section 14.2 allows."""
    found = _ONE_RANGE.fullmatch(header.strip())
    if found is None:
        return None
    first, last = found.groups()
    if first:
        start, end = int(first), int(last) if last else size - 1
        return (start, end) if not last or start <= end else None
    if last:  # the final so many bytes
        return (max(size - int(last), 0), size - 1) if int(last) else (size, size - 1)
    return None


def file_in_parts(path: Path, media_type: str, range_header: str | None) -> Response:
    size = path.stat().st_size
    wanted = _wanted(range_header, size) if range_header else None
    if wanted is None:
        return StreamingResponse(_chunks(path), media_type=media_type, headers={"Accept-Ranges": "bytes"})
    start, end = wanted
    if start >= size:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{size}", "Accept-Ranges": "bytes"})
    end = min(end, size - 1, start + PART_BYTES - 1)
    with path.open("rb") as fh:
        fh.seek(start)
        part = fh.read(end - start + 1)
    return Response(part, 206, media_type=media_type,
                    headers={"Content-Range": f"bytes {start}-{end}/{size}", "Accept-Ranges": "bytes"})


def download(content: bytes, media_type: str, headers: dict[str, str]) -> Response:
    """A file made in memory, streamed so that its size does not matter."""
    parts = (content[at:at + CHUNK_BYTES] for at in range(0, len(content), CHUNK_BYTES))
    return StreamingResponse(parts, media_type=media_type, headers=headers)
