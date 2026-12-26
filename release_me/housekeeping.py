"""What has to happen whether or not anyone is visiting: scans moved along, and footage and abandoned uploads deleted.

An always-on server does it in a loop. A website that sleeps is woken every minute by Google Cloud Scheduler, which
signs each call with an ID token for a service account of its own. Only that account is let in
(``RELEASE_ME_SCHEDULER_ACCOUNT``), with the website's address (``RELEASE_ME_BASE_URL``) as the token's audience
(https://docs.cloud.google.com/run/docs/triggering/using-scheduler).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from typing import Annotated, Any

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import Response

from . import retention
from .direct_upload import DirectUploads
from .scans import ScanRunner
from .storage import JobStore

log = logging.getLogger(__name__)
EVERY_S = 60.0
PATH = "/tasks/housekeeping"

# (token, audience) -> the token's claims; raises when it is not a genuine, current token for that audience
Verify = Callable[[str, str], Mapping[str, Any]]


def run(scans: ScanRunner, store: JobStore, direct: DirectUploads | None, sweep: bool = True) -> None:
    """One round: scans moved along, and with ``sweep`` what is due for deletion deleted. A part that fails is logged
    and does not stop the others, and a later round tries it again."""
    parts: list[tuple[str, Callable[[], None]]] = [("scans", scans.tick)]
    if sweep:
        parts.append(("footage", lambda: retention.sweep(store)))
        if direct is not None:
            parts.append(("uploads", direct.sweep))
    for name, part in parts:
        try:
            part()
        except Exception:  # noqa: BLE001 - logged; this must go on running
            log.exception("housekeeping of %s failed", name)


class Rounds:
    """A round each time it is called. Deletion is looked at only every ``retention.SWEEP_S``: its times are measured in
    hours, and the database charges for each record looked at."""

    def __init__(self, scans: ScanRunner, store: JobStore, direct: DirectUploads | None) -> None:
        self._parts = (scans, store, direct)
        self._swept: float | None = None

    def __call__(self) -> None:
        now = time.monotonic()
        sweep = self._swept is None or now - self._swept >= retention.SWEEP_S
        if sweep:
            self._swept = now
        run(*self._parts, sweep=sweep)


def google_verify(token: str, audience: str) -> Mapping[str, Any]:
    """Checked against Google's published keys, by Google's library (google.oauth2.id_token)."""
    from google.auth.exceptions import GoogleAuthError
    from google.auth.transport import requests
    from google.oauth2 import id_token

    try:
        return dict(id_token.verify_oauth2_token(token, requests.Request(), audience))  # type: ignore[no-untyped-call]
    except GoogleAuthError as exc:
        raise ValueError(str(exc)) from exc


def router(account: str, audience: str, work: Callable[[], None], verify: Verify = google_verify) -> APIRouter:
    routes = APIRouter()

    @routes.post(PATH, status_code=204)
    def housekeeping(authorization: Annotated[str, Header()] = "") -> Response:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(401, "Sign in first")
        try:
            claims = verify(token, audience)
        except ValueError as exc:
            log.warning("a housekeeping call was refused: %s", exc)
            raise HTTPException(401, "Sign in first") from None
        if claims.get("email") != account or claims.get("email_verified") is not True:
            log.warning("a housekeeping call from another account was refused")
            raise HTTPException(403, "Not allowed")
        work()
        return Response(status_code=204)

    return routes
