"""Parse production release documents (CSV or JSON) into ReleaseRecords.

CSV header (case-insensitive): release_id, full_name, age, profession,
location, release_type, signed, reference_image. Only full_name is required.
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
    clean = {k: v for k, v in clean.items() if v not in ("", None)}
    clean.setdefault("release_id", f"R{index + 1:04d}")
    if "age" in clean:
        try:
            clean["age"] = int(str(clean["age"]))
        except ValueError as exc:
            raise ReleaseParseError(f"Row {index + 1}: age must be a whole number") from exc
    if "signed" in clean and isinstance(clean["signed"], str):
        clean["signed"] = clean["signed"].lower() in _TRUE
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
            records.append(ReleaseRecord(**_normalise(row, i)))
        except ValidationError as exc:
            raise ReleaseParseError(f"Row {i + 1}: {exc.errors()[0]['msg']}") from exc
    ids = [r.release_id for r in records]
    if len(ids) != len(set(ids)):
        raise ReleaseParseError("Duplicate release_id values")
    return records
