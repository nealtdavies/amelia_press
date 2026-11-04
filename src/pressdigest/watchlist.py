"""Watchlist matching: names and keywords the reader wants flagged.

Matching is deterministic (no AI), case-insensitive, and respects word
boundaries, so "BBC" does not match "BBCs" and "Ann" does not match "Annual".
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache

MAX_TERM_LENGTH = 80


def normalise_term(raw: str) -> str | None:
    """Clean a user-entered term. Returns None if it is unusable."""
    term = " ".join(raw.split())
    if not term or len(term) > MAX_TERM_LENGTH:
        return None
    return term


@lru_cache(maxsize=512)
def _pattern(term: str) -> re.Pattern[str]:
    escaped = re.escape(term)
    # Only add a boundary where the term itself starts or ends with a word character.
    prefix = r"(?<!\w)" if re.match(r"\w", term) else ""
    suffix = r"(?!\w)" if re.search(r"\w$", term) else ""
    return re.compile(prefix + escaped + suffix, re.IGNORECASE)


def matching_terms(terms: Iterable[str], *texts: str | None) -> list[str]:
    """Return the terms that appear in any of the given texts, in input order."""
    haystack = "\n".join(t for t in texts if t)
    if not haystack:
        return []
    return [term for term in terms if _pattern(term).search(haystack)]
