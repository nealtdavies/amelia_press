"""AudD music recognition adapter (https://audd.io).

Facts this adapter relies on, all read from AudD's official Python SDK
(``audd`` 1.5.18, MIT licence, published by AudD LLC) and not guessed:

* ``AudD.recognize_enterprise(source, ...)`` is the long-file call. ``source`` may be
  a ``Path``; only the file's base name is sent along with the audio.
* It returns a list of ``EnterpriseMatch`` with ``artist``, ``title``, ``album``,
  ``label``, ``isrc``, ``upc``, ``score``, ``audio_id`` and ``start_seconds`` /
  ``end_seconds`` (the position in the file, computed by the SDK).
* ``audio_id`` is set only for matches from the account's own custom catalogue.
* ``score``, ``isrc`` and ``upc`` need AudD's Startup plan or higher.
* ``EnterpriseMatch`` has **no composer or publisher field**. They stay empty here,
  and the report says so.
* Server errors raise ``AudDError`` (and subclasses), network failures
  ``AudDConnectionError``.

Not confirmed by anything we could read, so deliberately not relied on:

* The scale of ``score``. It is typed ``int`` only. ``AUDD_SCORE_SCALE`` is an
  assumption that the first recorded real responses must confirm or correct.
* What the ``limit`` parameter counts, and the billing unit of the enterprise call.
* Whether production-library catalogues (Audio Network, BMG, ...) are in AudD's
  public database. ``music_eval`` exists to measure exactly that.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ..music import CATALOG_CUSTOM, CATALOG_PUBLIC, MusicMatch, MusicServiceError

# UNCONFIRMED: the SDK types ``score`` as an int without stating its range.
AUDD_SCORE_SCALE = 100
TOKEN_ENV = "AUDD_API_TOKEN"  # the variable audd.AudD() itself reads


class AuddRecogniser:
    vendor = "audd"

    def __init__(
        self,
        client: Any,
        error_types: tuple[type[Exception], ...],
        limit: int | None = None,
    ) -> None:
        """``client`` needs only ``recognize_enterprise``; ``error_types`` are the
        exceptions it raises for service failures (``audd.AudDError``)."""
        self._client = client
        self._errors = error_types
        self._limit = limit

    @classmethod
    def from_env(cls, limit: int | None = None) -> "AuddRecogniser":
        if not os.environ.get(TOKEN_ENV):
            raise ValueError(f"Music vendor 'audd' requires {TOKEN_ENV} (a paid AudD account: "
                             "programmes are confidential and must not go through a free tier)")
        try:
            import audd
        except ImportError as exc:  # pragma: no cover - exercised only without the extra
            raise ValueError("Music vendor 'audd' requires the SDK: pip install 'release-me[audd]'") from exc
        return cls(audd.AudD(), (audd.AudDError,), limit=limit)

    def identify(self, audio_path: Path) -> list[MusicMatch]:
        kwargs: dict[str, Any] = {}
        if self._limit is not None:
            kwargs["limit"] = self._limit
        try:
            raw = self._client.recognize_enterprise(audio_path, **kwargs)
        except self._errors as exc:
            raise MusicServiceError(f"AudD: {exc}") from exc
        return [self._convert(m) for m in raw]

    @staticmethod
    def _convert(m: Any) -> MusicMatch:
        score = getattr(m, "score", None)
        custom_id = getattr(m, "audio_id", None)
        return MusicMatch(
            vendor="audd",
            title=m.title, artist=m.artist, album=m.album, label=m.label,
            isrc=m.isrc, upc=m.upc,
            start_s=m.start_seconds, end_s=m.end_seconds,
            score=float(score) if score is not None else None,
            confidence=(min(max(score / AUDD_SCORE_SCALE, 0.0), 1.0) if score is not None else None),
            catalog=CATALOG_CUSTOM if custom_id is not None else CATALOG_PUBLIC,
            custom_id=custom_id,
        )
