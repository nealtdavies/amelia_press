"""Article text extraction and page classification."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date

import trafilatura
from htmldate import find_date

from . import db

# Generic signs that a site has refused or challenged automated access.
# When any of these appear, the source is stopped for the run. We never try to
# get past them.
CHALLENGE_PHRASES: tuple[str, ...] = (
    "verify you are human",
    "are you a robot",
    "unusual traffic",
    "access denied",
    "checking your browser",
    "enable javascript and cookies to continue",
)

# Code and comments often contain words like "access denied" (CSS comments, scripts), so
# challenge phrases are only looked for in what a visitor could actually read.
_HIDDEN = re.compile(r"<(script|style|noscript)\b.*?</\1\s*>|<!--.*?-->", re.S | re.I)


def _visible(html: str) -> str:
    return _HIDDEN.sub(" ", html)


log = logging.getLogger(__name__)


def published_date(html: str, url: str) -> date | None:
    """The article's own publish date, or None if the page does not state one.

    Only the page's metadata and date markup, and a date in its address, are used: the
    first publication date, not the last update. Dates mentioned in the text are ignored.
    """
    try:
        found = find_date(html, extensive_search=False, original_date=True, url=url)
        return date.fromisoformat(found) if found else None
    except Exception:  # noqa: BLE001 - a date we cannot read is treated as unknown
        log.debug("no publish date for %s", url, exc_info=True)
        return None


BLOCK_STATUS_CODES = frozenset({401, 403, 429})


@dataclass(frozen=True)
class Extraction:
    status: str
    text: str | None
    word_count: int
    note: str | None = None


def classify_page(
    *,
    http_status: int | None,
    html: str,
    url: str,
    min_words: int,
    paywall_phrases: list[str],
) -> Extraction:
    """Decide what a loaded page contains and extract the article text."""
    lowered = html.lower()
    visible = _visible(html).lower()

    if http_status in BLOCK_STATUS_CODES or any(p in visible for p in CHALLENGE_PHRASES):
        return Extraction(db.BLOCKED, None, 0, f"site refused access (HTTP {http_status})")
    if http_status is not None and http_status >= 400:
        return Extraction(db.FAILED, None, 0, f"HTTP {http_status}")

    text = trafilatura.extract(
        html,
        url=url,
        include_comments=False,
        include_tables=False,
        favor_precision=True,
    )
    text = (text or "").strip()
    words = len(text.split())
    paywalled = any(p.lower() in lowered for p in paywall_phrases)

    if words >= min_words and not paywalled:
        return Extraction(db.FULL, text, words)
    if paywalled and words < min_words:
        return Extraction(db.LOGIN_REQUIRED, text or None, words, "sign-in or paywall shown")
    if words > 0:
        return Extraction(db.PARTIAL, text, words, "only a preview was available")
    return Extraction(db.FAILED, None, 0, "no article text found")
