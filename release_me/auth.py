"""Signing in with Google or Microsoft (OpenID Connect), and who may see what.

Authlib runs the exchange and checks the reply: signature, issuer, audience, expiry and the one-time nonce. PKCE is
used with both. We keep no passwords and no provider tokens. The browser holds one signed cookie with our own user id
in it, and the account is looked up again on every request, so removing someone takes effect at once.

Sources: https://developers.google.com/identity/openid-connect/openid-connect,
https://learn.microsoft.com/entra/identity-platform/id-token-claims-reference,
https://docs.authlib.org/en/latest/client/starlette.html
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Awaitable, Callable
from typing import Annotated, Any
from urllib.parse import quote, urlsplit

from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from .accounts import AccountError, AccountStore, Identity, User
from .billing import rate_text, scan_price_pence
from .config import Settings
from .limits import BodyLimit
from .pages import render_page

log = logging.getLogger(__name__)

SESSION_HOURS = 12
# Firebase Hosting, which gives the website its address, passes on only a cookie of this name
# (https://firebase.google.com/docs/hosting/manage-cache#using_cookies).
SESSION_COOKIE = "__session"
MIN_SECRET_CHARS = 32
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# The tenant Microsoft gives every personal account, so it says nothing about an employer.
MICROSOFT_PERSONAL_TENANT = "9188040d-6c67-4c5b-b112-36a304b66dad"
MICROSOFT_ISSUER = "https://login.microsoftonline.com/{tid}/v2.0"
PROVIDERS = {
    "google": ("Google", "https://accounts.google.com/.well-known/openid-configuration"),
    "microsoft": ("Microsoft", "https://login.microsoftonline.com/common/v2.0/.well-known/openid-configuration"),
}
DEV_IDENTITY = Identity(provider="dev", subject="local", name="Local Developer", email="local@localhost")


class SignInRequired(Exception):
    """Nobody is signed in."""


class CompanyRequired(Exception):
    """Signed in, but not yet in a company."""


class AgreementRequired(Exception):
    """In a company, but has not accepted the agreement as it now reads."""


def microsoft_issuer_ok(claims: Any, value: str) -> bool:
    """Microsoft's shared address publishes a template for the issuer: each token names its own tenant in it."""
    return bool(claims.get("tid")) and value == MICROSOFT_ISSUER.format(tid=claims["tid"])


def identity_from(provider: str, claims: dict[str, Any]) -> Identity:
    if provider == "google":
        subject, organisation = claims["sub"], claims.get("hd")
    else:
        tenant = claims["tid"]
        subject = f"{tenant}:{claims['oid']}"
        organisation = tenant if tenant != MICROSOFT_PERSONAL_TENANT else None
    email = str(claims.get("email") or claims.get("preferred_username") or "")
    name = " ".join("".join(c for c in str(claims.get("name") or "") if c.isprintable()).split())[:80]
    # Google says whether it has checked the address. Microsoft's ``email`` can be set by whoever runs the tenant
    # (https://learn.microsoft.com/en-us/entra/identity-platform/claims-validation), so it is
    # never taken as proof of anything.
    verified = provider == "google" and claims.get("email_verified") is True
    return Identity(provider=provider, subject=subject, email=email, email_verified=verified, organisation=organisation,
                    name=name if len(name) > 1 else email[:80] or "Unnamed user")  # sign-offs need a name


def local_path(target: str | None) -> str:
    """Where to go after signing in: only ever a page of ours."""
    if not target or not target.startswith("/") or target.startswith(("//", "/\\")) or not target.isprintable():
        return "/"
    return target


def _developer(accounts: AccountStore) -> str:
    user = accounts.sign_in(DEV_IDENTITY)
    if user.company_id is None:
        accounts.create_company(user.user_id, "Local company")
    return user.user_id


def signed_in(request: Request) -> User:
    accounts: AccountStore = request.app.state.accounts
    user_id = request.app.state.developer or request.session.get("user_id")
    found = accounts.user(user_id) if user_id else None
    if found is None:
        raise SignInRequired
    return found


def in_company(request: Request, user: Annotated[User, Depends(signed_in)]) -> User:
    if user.company_id is None:
        raise CompanyRequired
    # With sign-in off (one computer, one developer) there is nobody to bind.
    state = request.app.state
    if state.developer is None and not state.acceptances.accepted(user, state.legal.agreement):
        raise AgreementRequired
    return user


SignedIn = Annotated[User, Depends(signed_in)]
Member = Annotated[User, Depends(in_company)]


def _check(settings: Settings) -> None:
    if settings.auth_mode == "dev":
        if settings.base_url.startswith("https://"):
            raise ValueError("RELEASE_ME_AUTH_MODE=dev signs everyone in without asking. It is for one computer only.")
        log.warning("Sign-in is off (RELEASE_ME_AUTH_MODE=dev): anyone who can reach this server is let in")
    elif settings.auth_mode != "oidc":
        raise ValueError(f"RELEASE_ME_AUTH_MODE must be oidc or dev, not '{settings.auth_mode}'")
    elif settings.google_client_id or settings.microsoft_client_id:
        if len(settings.session_secret) < MIN_SECRET_CHARS:
            raise ValueError(f"RELEASE_ME_SESSION_SECRET must be at least {MIN_SECRET_CHARS} random characters")


def install(app: FastAPI, settings: Settings, accounts: AccountStore, *, fact_checking: bool,
            outside_europe: bool) -> None:
    """Sessions, sign-in routes, and the checks every request goes through."""
    _check(settings)
    app.state.accounts = accounts
    app.state.developer = _developer(accounts) if settings.auth_mode == "dev" else None
    secure = settings.base_url.startswith("https://")
    oauth = OAuth()
    keys = {"google": (settings.google_client_id, settings.google_client_secret),
            "microsoft": (settings.microsoft_client_id, settings.microsoft_client_secret)}
    offered = [p for p in PROVIDERS if settings.auth_mode == "oidc" and all(keys[p])]
    for provider in offered:
        client_id, client_secret = keys[provider]
        oauth.register(provider, server_metadata_url=PROVIDERS[provider][1], client_id=client_id,
                       client_secret=client_secret,
                       client_kwargs={"scope": "openid email profile", "code_challenge_method": "S256"})
    router = APIRouter()

    def _client(provider: str) -> Any:
        if provider not in offered:
            raise HTTPException(404, "That way of signing in is not available")
        return oauth.create_client(provider)

    @router.get("/sign-in", response_class=HTMLResponse)
    def sign_in_page(request: Request, next: str | None = None, problem: str | None = None) -> Response:
        if settings.auth_mode == "dev":
            return RedirectResponse(local_path(next), 303)
        return HTMLResponse(render_page(
            "sign_in.html", title="Sign in", free_minutes=settings.free_test_minutes, failed=problem is not None,
            providers=[{"name": PROVIDERS[p][0], "url": f"/auth/{p}?next={quote(local_path(next), safe='')}"}
                       for p in offered]))

    @router.get("/auth/{provider}")
    async def start(request: Request, provider: str, next: str | None = None) -> Response:
        client = _client(provider)
        request.session["next"] = local_path(next)
        try:
            return await client.authorize_redirect(request, f"{settings.base_url}/auth/{provider}/callback")
        except Exception:  # noqa: BLE001 - the provider could not be reached
            log.exception("sign-in with %s could not start", provider)
            return RedirectResponse("/sign-in?problem=1", 303)

    @router.get("/auth/{provider}/callback")
    async def callback(request: Request, provider: str) -> Response:
        client = _client(provider)
        options = {"iss": {"essential": True, "validate": microsoft_issuer_ok}} if provider == "microsoft" else None
        try:
            token = await client.authorize_access_token(request, claims_options=options)
            identity = identity_from(provider, dict(token["userinfo"]))
        except (OAuthError, KeyError, ValueError) as exc:  # refused, cancelled, stale or not genuine
            log.warning("sign-in with %s refused: %s", provider, type(exc).__name__)
            return RedirectResponse("/sign-in?problem=1", 303)
        except Exception:  # noqa: BLE001 - never show a provider's error to the visitor
            log.exception("sign-in with %s failed", provider)
            return RedirectResponse("/sign-in?problem=1", 303)
        target = local_path(request.session.get("next"))
        request.session.clear()  # nothing from before signing in is carried over
        request.session["user_id"] = accounts.sign_in(identity).user_id
        return RedirectResponse(target, 303)

    @router.post("/sign-out")
    def sign_out(request: Request) -> Response:
        request.session.clear()
        return RedirectResponse("/", 303)

    app.include_router(router)

    def _wants_page(request: Request) -> bool:
        return not request.url.path.startswith("/api/")

    @app.exception_handler(SignInRequired)
    async def _sign_in_first(request: Request, exc: Exception) -> Response:
        if not _wants_page(request):
            return JSONResponse({"detail": "Sign in first"}, 401)
        if request.url.path == "/" and request.method == "GET":
            return HTMLResponse(render_page(
                "landing.html", title="Know before you broadcast", free_minutes=settings.free_test_minutes,
                rate=rate_text(settings.price_pence, settings.price_minutes, settings.currency),
                fact_rate=rate_text(settings.price_pence + settings.fact_price_pence, settings.price_minutes,
                                    settings.currency),
                example_price=scan_price_pence(settings, 45 * 60, False),
                example_fact_price=scan_price_pence(settings, 45 * 60, True) if fact_checking else None,
                currency=settings.currency, outside_europe=outside_europe))
        here = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(f"/sign-in?next={quote(here, safe='')}", 303)

    @app.exception_handler(CompanyRequired)
    async def _company_first(request: Request, exc: Exception) -> Response:
        if not _wants_page(request):
            return JSONResponse({"detail": "Name your company or accept an invitation first"}, 403)
        return RedirectResponse("/welcome", 303)

    @app.exception_handler(AgreementRequired)
    async def _agreement_first(request: Request, exc: Exception) -> Response:
        if not _wants_page(request):
            return JSONResponse({"detail": "Accept the current agreement first"}, 403)
        here = request.url.path if request.method == "GET" else "/"
        return RedirectResponse(f"/agreement?next={quote(here, safe='')}", 303)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> Response:
        if not _wants_page(request):
            return await http_exception_handler(request, exc)
        return HTMLResponse(render_page("message.html", title="Release Me", message=exc.detail), exc.status_code)

    @app.exception_handler(AccountError)
    async def _account_error(request: Request, exc: AccountError) -> Response:
        if not _wants_page(request):
            return JSONResponse({"detail": str(exc)}, exc.status)
        return HTMLResponse(render_page("message.html", title="Release Me", message=str(exc)), exc.status)

    # Added first, so it sits inside the checks below and inside the session it reads.
    # Storage does not run out of room as a disk does, so with a bucket there is no disk to watch.
    upload_dir = None if settings.upload_bucket else settings.jobs_dir
    app.add_middleware(BodyLimit, upload_bytes=settings.max_upload_bytes, upload_dir=upload_dir,
                       keep_free=settings.min_free_bytes, open_to_all=settings.auth_mode == "dev")

    @app.middleware("http")
    async def _guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        """Changes are accepted only from our own pages, and every reply carries the usual protections."""
        if request.method not in SAFE_METHODS:
            sent_by = request.headers.get("origin")
            ours = (urlsplit(settings.base_url).netloc, request.headers.get("host"))
            if (sent_by is not None and urlsplit(sent_by).netloc not in ours
                    or request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none")):
                return JSONResponse({"detail": "This request did not come from Release Me"}, 403)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Content-Security-Policy", "frame-ancestors 'none'; base-uri 'self'")
        response.headers.setdefault("Cache-Control", "private, no-store")
        if secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    app.add_middleware(SessionMiddleware, secret_key=settings.session_secret or secrets.token_urlsafe(48),
                       session_cookie=SESSION_COOKIE, max_age=SESSION_HOURS * 3600, same_site="lax", https_only=secure)
