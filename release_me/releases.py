"""Parse production release documents (CSV or JSON) into ReleaseRecords.

CSV header (case-insensitive): release_id, full_name, age, profession,
location, release_type, signed, is_minor, consent_by,
identification_allowed (full | first_name | none). Only full_name is required.

A ``reference_image`` column is ignored. It names a file on the server, so only the server may set it, from a photo
added with a release form (``projects.ProjectStore.releases_for``).
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from pydantic import ValidationError

from .models import ReleaseRecord

_TRUE = {"1", "true", "yes", "y", "signed"}


class ReleaseParseError(ValueError):
    pass


def _normalise(row: dict[str, object], index: int) -> dict[str, object]:
    clean = {str(k).strip().lower(): v for k, v in row.items() if k is not None}
    clean = {k: (v.strip() if isinstance(v, str) else v) for k, v in clean.items()}
    clean = {k: v for k, v in clean.items() if v not in ("", None) and k != "reference_image"}
    clean.setdefault("release_id", f"R{index + 1:04d}")
    if "age" in clean:
        try:
            clean["age"] = int(str(clean["age"]))
        except ValueError as exc:
            raise ReleaseParseError(f"Row {index + 1}: age must be a whole number") from exc
    for key in ("signed", "is_minor"):
        if key in clean and isinstance(clean[key], str):
            clean[key] = str(clean[key]).lower() in _TRUE
    if "identification_allowed" in clean:
        clean["identification_allowed"] = (
            str(clean["identification_allowed"]).lower().replace(" ", "_").replace("-", "_")
        )
    return clean


def parse_releases(path: Path) -> list[ReleaseRecord]:
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".json":
        try:
            rows = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ReleaseParseError(f"Invalid JSON: {exc}") from exc
        if not isinstance(rows, list):
            raise ReleaseParseError("JSON releases must be a list of objects")
    elif path.suffix.lower() == ".csv":
        rows = list(csv.DictReader(io.StringIO(text)))
    else:
        raise ReleaseParseError(f"Unsupported release file type: {path.suffix}")

    records: list[ReleaseRecord] = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ReleaseParseError(f"Row {i + 1}: expected an object")
        try:
            records.append(ReleaseRecord.model_validate(_normalise(row, i)))
        except ValidationError as exc:
            raise ReleaseParseError(f"Row {i + 1}: {exc.errors()[0]['msg']}") from exc
    ids = [r.release_id for r in records]
    if len(ids) != len(set(ids)):
        raise ReleaseParseError("Duplicate release_id values")
    return records
