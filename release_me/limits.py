"""Refuse a request body that is too big, before it is received.

The web framework reads a whole upload to disk before it asks who is sending it, so without this a stranger could
fill the server's disk. Signed-out visitors may send very little; the large limits are for signed-in uploads.
"""

from __future__ import annotations

import re

from fastapi import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .uploads import MAX_FORM_BYTES

SIGNED_OUT_BYTES = 64 * 1024
OTHER_BYTES = 2 * 1024 * 1024  # review decisions, settings, typed names
FORMS_BYTES = 25 * MAX_FORM_BYTES  # release forms added together in one go
MULTIPART_BYTES = 1024 * 1024  # the wrapping around the files of an upload
FORMS_PATH = re.compile(r"^/(projects|episodes)/[^/]+/forms$")
CONFIRM_PATH = re.compile(r"^/forms/[^/]+$")  # a form being confirmed, perhaps with a photo
TOO_BIG = "That is too big to upload."
SIGN_IN = "Sign in first"


class BodyLimit:
    """ASGI middleware. It reads the session, so it must be added inside the session middleware."""

    def __init__(self, app: ASGIApp, *, upload_bytes: int, open_to_all: bool = False) -> None:
        self.app = app
        self._upload_bytes = upload_bytes
        self._open_to_all = open_to_all  # sign-in switched off, on a developer's own computer

    def _signed_in(self, scope: Scope) -> bool:
        return self._open_to_all or bool(scope.get("session", {}).get("user_id"))

    def _limit(self, path: str) -> int:
        if path == "/api/jobs":  # a master and, for a one-off scan, its release list
            return self._upload_bytes + MAX_FORM_BYTES + MULTIPART_BYTES
        if FORMS_PATH.match(path):
            return FORMS_BYTES
        if CONFIRM_PATH.match(path):
            return MAX_FORM_BYTES + MULTIPART_BYTES
        return OTHER_BYTES

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        signed_in = self._signed_in(scope)
        limit = self._limit(scope["path"]) if signed_in else SIGNED_OUT_BYTES
        status, detail = (413, TOO_BIG) if signed_in else (401, SIGN_IN)
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > limit):
            await JSONResponse({"detail": detail}, status)(scope, receive, send)
            return
        received = 0

        async def counted() -> Message:
            """For a body sent without saying its length: stop as soon as it passes the limit."""
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise HTTPException(status, detail)
            return message

        await self.app(scope, counted, send)
