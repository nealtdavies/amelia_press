"""Saving an uploaded file to disk within a size limit."""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path

from fastapi import HTTPException, UploadFile

CHUNK_BYTES = 1024 * 1024
MAX_FORM_BYTES = 20 * 1024 * 1024


async def save_upload(upload: UploadFile, dest: Path, limit: int) -> None:
    written = 0
    with dest.open("wb") as fh:
        while chunk := await upload.read(CHUNK_BYTES):
            written += len(chunk)
            if written > limit:
                raise HTTPException(413, "File exceeds the maximum upload size")
            fh.write(chunk)
    if written == 0:
        raise HTTPException(400, f"Uploaded file '{upload.filename}' is empty")


def extension(upload: UploadFile, allowed: Collection[str], what: str) -> str:
    ext = Path(upload.filename or "").suffix.lower()
    if ext not in allowed:
        raise HTTPException(415, f"Unsupported {what} type '{ext}'. Allowed: {', '.join(sorted(allowed))}")
    return ext
