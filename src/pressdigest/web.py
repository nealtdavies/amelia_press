"""The private website: one page per day, a tab per publication, a watchlist."""

from __future__ import annotations

import secrets
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import auth, db
from .config import Settings
from .pipeline import today_local
from .watchlist import matching_terms, normalise_term

PACKAGE_DIR = Path(__file__).parent

STATUS_LABELS = {
    db.FULL: "Full article",
    db.PARTIAL: "Preview only",
    db.LOGIN_REQUIRED: "Sign-in needed",
    db.BLOCKED: "Site refused access",
    db.FAILED: "Could not be read",
    db.PENDING: "Not yet processed",
    db.HEADLINE: "Headline",
}

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; style-src 'self'; img-src 'self'; "
                               "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


@dataclass
class Card:
    article: db.Article
    publication: str
    flags: list[str]
    status_label: str


@dataclass
class DayView:
    day: date
    cards_by_source: dict[str, list[Card]] = field(default_factory=dict)
    flagged: list[Card] = field(default_factory=list)
    top_stories: list[dict[str, Any]] = field(default_factory=list)


def _safe_url(url: str) -> str:
    return url if url.startswith(("https://", "http://")) else "#"


def build_day_view(settings: Settings, database: db.Database, day: date) -> DayView:
    names = {s.key: s.name for s in settings.sources}
    terms = [row["term"] for row in database.watch_terms()]
    view = DayView(day=day)
    by_id: dict[int, Card] = {}
    grouped: dict[str, list[Card]] = defaultdict(list)
    for article in database.articles_for_date(day, with_body=True):
        flags = matching_terms(terms, article.title, article.summary, article.feed_summary,
                               article.body_text)
        card = Card(
            article=_without_body(article),
            publication=names.get(article.source_key, article.source_key),
            flags=flags,
            status_label=STATUS_LABELS.get(article.status, article.status),
        )
        grouped[article.source_key].append(card)
        by_id[article.id] = card
        if flags:
            view.flagged.append(card)
    view.cards_by_source = dict(grouped)

    overview = database.overview(day) or {}
    for story in overview.get("top_stories", []):
        members = [by_id[i] for i in story.get("article_ids", []) if i in by_id]
        if members:
            view.top_stories.append({"headline": story["headline"], "summary": story["summary"],
                                     "members": members,
                                     "flags": sorted({f for m in members for f in m.flags})})
    return view


def _without_body(article: db.Article) -> db.Article:
    return db.Article(**{**article.__dict__, "body_text": None})


def create_app(settings: Settings, database: db.Database,
               trigger_run: Callable[[], None] | None = None,
               is_healthy: Callable[[], bool] | None = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    templates = Jinja2Templates(directory=str(PACKAGE_DIR / "templates"))
    templates.env.filters["safe_url"] = _safe_url
    templates.env.filters["localtime"] = lambda value: format_time(value, settings)
    throttle = auth.LoginThrottle()

    app.add_middleware(
        SessionMiddleware,
        secret_key=auth.session_secret(settings.data_dir),
        session_cookie="pd_session",
        max_age=settings.site.session_hours * 3600,
        same_site="lax",
        https_only=settings.site.secure_cookies,
    )
    app.mount("/static", StaticFiles(directory=str(PACKAGE_DIR / "static")), name="static")

    @app.middleware("http")
    async def _headers(request: Request, call_next: Callable[..., Any]) -> Response:
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    def _csrf_token(request: Request) -> str:
        token = request.session.get("csrf")
        if not token:
            token = secrets.token_urlsafe(32)
            request.session["csrf"] = token
        return token

    def _check_csrf(request: Request, token: str) -> None:
        expected = request.session.get("csrf")
        if not expected or not secrets.compare_digest(expected, token):
            raise HTTPException(status_code=400, detail="Form expired. Go back and try again.")

    def _signed_in(request: Request) -> bool:
        return request.session.get("auth") is True

    def _render(request: Request, name: str, context: dict[str, Any],
                status_code: int = 200) -> HTMLResponse:
        base = {"site_title": settings.site.title, "csrf": _csrf_token(request)}
        return templates.TemplateResponse(request, name, {**base, **context},
                                          status_code=status_code)

    @app.get("/healthz", response_class=PlainTextResponse)
    def healthz() -> PlainTextResponse:
        """Used by the watchdog. 503 when the daily scheduler has stopped."""
        if is_healthy is not None and not is_healthy():
            return PlainTextResponse("scheduler stopped", status_code=503)
        return PlainTextResponse("ok")

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request) -> Response:
        if _signed_in(request):
            return RedirectResponse("/", status_code=303)
        return _render(request, "login.html", {"error": None})

    @app.post("/login", response_class=HTMLResponse)
    def login(request: Request, password: str = Form(...), csrf: str = Form(...)) -> Response:
        _check_csrf(request, csrf)
        client = request.client.host if request.client else "unknown"
        if throttle.is_locked(client):
            return _render(request, "login.html",
                           {"error": "Too many attempts. Try again in 15 minutes."}, 429)
        stored = auth.load_password_hash(settings.data_dir)
        if stored is None or not auth.verify_password(password, stored):
            throttle.record_failure(client)
            return _render(request, "login.html", {"error": "Incorrect password."}, 401)
        throttle.reset(client)
        request.session.clear()
        request.session["auth"] = True
        return RedirectResponse("/", status_code=303)

    @app.post("/logout")
    def logout(request: Request, csrf: str = Form(...)) -> Response:
        _check_csrf(request, csrf)
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    def _latest_day() -> date:
        dates = database.digest_dates(limit=1)
        return dates[0] if dates else today_local(settings)

    def _valid_tab(tab: str) -> str:
        sources = settings.enabled_sources()
        return tab if tab in {"top", "watchlist", "status", *(s.key for s in sources)} else "top"

    @app.get("/")
    def home(request: Request, tab: str = "top") -> Response:
        """Always open on the newest day that has stories."""
        if not _signed_in(request):
            return RedirectResponse("/login", status_code=303)
        url = f"/day/{_latest_day().isoformat()}?tab={_valid_tab(tab)}"
        return RedirectResponse(url, status_code=303)

    @app.get("/latest.json")
    def latest(request: Request) -> JSONResponse:
        """Small status check the page polls to know when newer content exists."""
        if not _signed_in(request):
            return JSONResponse({"error": "signed out"}, status_code=401)
        return JSONResponse({"latest": _latest_day().isoformat(),
                             "version": content_version(database)})

    @app.get("/day/{day}", response_class=HTMLResponse)
    def day_page(request: Request, day: str, tab: str = "top") -> Response:
        if not _signed_in(request):
            return RedirectResponse("/login", status_code=303)
        try:
            selected = date.fromisoformat(day)
        except ValueError as exc:
            raise HTTPException(status_code=404) from exc

        view = build_day_view(settings, database, selected)
        sources = settings.enabled_sources()
        tab = _valid_tab(tab)
        dates = database.digest_dates(limit=60)
        older = next((d for d in dates if d < selected), None)
        newer = next((d for d in reversed(dates) if d > selected), None)
        health = database.source_health()
        last_run = database.last_run()
        return _render(request, "day.html", {
            "view": view,
            "tab": tab,
            "sources": sources,
            "older": older,
            "newer": newer,
            "terms": database.watch_terms(),
            "health": health,
            "attention": [s for s in sources
                          if s.key in health and health[s.key]["state"] != "ok"],
            "last_run": last_run,
            "latest": dates[0] if dates else selected,
            "last_updated": database.last_completed_at(),
            "version": content_version(database),
            "unread_statuses": db.UNREAD_STATUSES,
            "notice": request.query_params.get("notice"),
            "can_run": trigger_run is not None,
        })

    def _back(day: str, tab: str, notice: str | None = None) -> RedirectResponse:
        try:
            date.fromisoformat(day)
        except ValueError:
            day = today_local(settings).isoformat()
        url = f"/day/{day}?tab={tab}"
        if notice:
            url += f"&notice={notice}"
        return RedirectResponse(url, status_code=303)

    @app.post("/watchlist/add")
    def add_term(request: Request, term: str = Form(...), csrf: str = Form(...),
                 day: str = Form("")) -> Response:
        if not _signed_in(request):
            return RedirectResponse("/login", status_code=303)
        _check_csrf(request, csrf)
        clean = normalise_term(term)
        if clean is None:
            return _back(day, "watchlist", "invalid-term")
        database.add_watch_term(clean)
        return _back(day, "watchlist")

    @app.post("/watchlist/{term_id}/delete")
    def delete_term(request: Request, term_id: int, csrf: str = Form(...),
                    day: str = Form("")) -> Response:
        if not _signed_in(request):
            return RedirectResponse("/login", status_code=303)
        _check_csrf(request, csrf)
        database.delete_watch_term(term_id)
        return _back(day, "watchlist")

    @app.post("/run-now")
    def run_now(request: Request, csrf: str = Form(...), day: str = Form("")) -> Response:
        if not _signed_in(request):
            return RedirectResponse("/login", status_code=303)
        _check_csrf(request, csrf)
        if trigger_run is None:
            raise HTTPException(status_code=404)
        trigger_run()
        return _back(day, "status", "run-started")

    return app


def content_version(database: db.Database) -> str:
    """Changes whenever a run finishes, so open pages know to refresh."""
    return database.last_completed_at() or "none"


def format_time(value: str | None, settings: Settings) -> str:
    """ISO timestamp (UTC) to local 'Tue 4 Nov 06:31'."""
    if not value:
        return ""
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return value
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    local = moment.astimezone(settings.schedule.tz)
    return f"{local:%a} {local.day} {local:%b %H:%M}"

