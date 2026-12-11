"""The operator's control page.

Runs on its own port, bound to this machine only (never published through the
tunnel), so it needs no password: anyone who can open it is already at the
server. Because a web page in the operator's own browser could still try to
send requests to it, every request must carry a localhost Host header and
every form post must come from the page itself.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import alerts, auth, browser, db
from .checks import check_source
from .config import Settings
from .web import PACKAGE_DIR, SECURITY_HEADERS, format_time

log = logging.getLogger(__name__)

LOOPBACK = "127.0.0.1"
LOG_LINES = 200
SIGNINS_FILE = "admin-signins.json"


class Jobs:
    """Background jobs started from the page, one per publication at a time."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}

    def snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {k: dict(v) for k, v in self._jobs.items()}

    def start(self, key: str, kind: str, work: Callable[[], dict[str, Any]],
              browser_lock: threading.Lock) -> bool:
        with self._lock:
            if self._jobs.get(key, {}).get("state") == "running":
                return False
            self._jobs[key] = {"kind": kind, "state": "running", "summary": "", "details": []}

        def _target() -> None:
            if not browser_lock.acquire(blocking=False):
                result: dict[str, Any] = {
                    "ok": False, "details": [],
                    "summary": "The browser is busy (a run or another window is open). "
                               "Try again when it has finished."}
            else:
                try:
                    result = work()
                except Exception as exc:
                    log.exception("admin job %s/%s failed", key, kind)
                    result = {"ok": False, "details": [],
                              "summary": f"{type(exc).__name__}: {str(exc)[:300]}"}
                finally:
                    browser_lock.release()
            with self._lock:
                self._jobs[key] = {"kind": kind, "state": "done", **result}

        threading.Thread(target=_target, name=f"admin-{kind}-{key}", daemon=True).start()
        return True


def _read_signins(settings: Settings) -> dict[str, str]:
    path = settings.data_dir / SIGNINS_FILE
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _record_signin(settings: Settings, key: str) -> None:
    data = _read_signins(settings)
    data[key] = datetime.now(timezone.utc).isoformat()
    (settings.data_dir / SIGNINS_FILE).write_text(json.dumps(data), encoding="utf-8")


def _tail(path: Path, lines: int) -> str:
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 64_000))
            text = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(text.splitlines()[-lines:])


def create_admin_app(settings: Settings, database: db.Database,
                     trigger_run: Callable[[], None], browser_lock: threading.Lock) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    templates = Jinja2Templates(directory=str(PACKAGE_DIR / "templates"))
    templates.env.filters["localtime"] = lambda value: format_time(value, settings)
    app.mount("/static", StaticFiles(directory=str(PACKAGE_DIR / "static")), name="static")
    jobs = Jobs()
    allowed_hosts = {f"127.0.0.1:{settings.admin.port}", f"localhost:{settings.admin.port}"}

    @app.middleware("http")
    async def _guard(request: Request, call_next: Callable[..., Any]) -> Response:
        # Blocks DNS rebinding (a web page pointing its own name at 127.0.0.1) ...
        if request.headers.get("host", "") not in allowed_hosts:
            return PlainTextResponse("Forbidden", status_code=403)
        # ... and forms or scripts on other websites posting to this page.
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin")
            site = request.headers.get("sec-fetch-site")
            if site is not None:
                # The browser says where the request came from; "null" origins are
                # normal for forms on pages sent with Referrer-Policy: no-referrer.
                blocked = site not in ("same-origin", "none")
            else:
                blocked = origin is not None and urlsplit(origin).netloc not in allowed_hosts
            if blocked:
                return PlainTextResponse("Forbidden", status_code=403)
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    def _render(request: Request, name: str, section: str,
                context: dict[str, Any]) -> HTMLResponse:
        base = {"site_title": f"{settings.site.title} · Control", "section": section,
                "notice": request.query_params.get("notice"),
                "error": request.query_params.get("error")}
        return templates.TemplateResponse(request, name, {**base, **context})

    def _redirect(path: str, notice: str | None = None, error: str | None = None) -> Response:
        query = f"?notice={notice}" if notice else f"?error={error}" if error else ""
        return RedirectResponse(f"{path}{query}", status_code=303)

    def _source(key: str) -> Any:
        source = settings.source(key)
        if source is None:
            raise HTTPException(status_code=404)
        return source

    @app.get("/")
    def home() -> Response:
        return RedirectResponse("/publications", status_code=303)

    @app.get("/publications", response_class=HTMLResponse)
    def publications(request: Request) -> Response:
        health = database.source_health()
        signins = _read_signins(settings)
        snapshot = jobs.snapshot()
        rows = []
        for s in settings.sources:
            h = health.get(s.key)
            if s.mode == "headlines":
                access, tone = "No sign-in needed (headlines only)", "ok"
            elif not s.needs_login:
                access, tone = "Free · connected (no sign-in needed)", "ok"
            elif h is not None and h["state"] == "login_required":
                access, tone = "Sign-in has expired", "bad"
            elif s.key in signins:
                access, tone = f"Signed in {format_time(signins[s.key], settings)}", "ok"
            else:
                access, tone = "Not signed in yet", "warn"
            rows.append({"source": s, "access": access, "tone": tone,
                         "job": snapshot.get(s.key), "health": h})
        busy = any(j["state"] == "running" for j in snapshot.values())
        return _render(request, "admin_publications.html", "publications",
                       {"rows": rows, "refresh": busy})

    @app.post("/publications/{key}/signin")
    def signin(key: str) -> Response:
        source = _source(key)
        if source.mode != "full" or not source.needs_login:
            return _redirect("/publications", error="no-signin-needed")

        def work() -> dict[str, Any]:
            closed_by_user = browser.interactive_login(settings.profile_dir, settings.browser,
                                                       [source.login_url or source.homepage])
            _record_signin(settings, key)
            if not closed_by_user:
                return {"ok": True, "details": [],
                        "summary": f"The window was open for {browser.SIGNIN_WINDOW_MINUTES} "
                                   "minutes, so it was closed to let the daily updates run. "
                                   "Use Check access to confirm the sign-in worked."}
            return {"ok": True, "summary": "Sign-in window closed. Sign-in saved.",
                    "details": []}

        started = jobs.start(key, "signin", work, browser_lock)
        return _redirect("/publications", notice="signin-opening" if started else "busy")

    @app.post("/publications/{key}/check")
    def check(key: str) -> Response:
        source = _source(key)

        def work() -> dict[str, Any]:
            with browser.fetcher(settings.profile_dir, settings.browser) as fetch:
                result = check_source(source, fetch)
            return {"ok": result.ok, "summary": result.summary, "details": result.details}

        started = jobs.start(key, "check", work, browser_lock)
        return _redirect("/publications", notice="checking" if started else "busy")

    @app.get("/run", response_class=HTMLResponse)
    def run_page(request: Request) -> Response:
        last = database.last_run()
        detail: dict[str, Any] = {}
        if last is not None and last["detail"]:
            try:
                detail = json.loads(last["detail"])
            except ValueError:
                detail = {}
        return _render(request, "admin_run.html", "run", {
            "last": last,
            "counts": detail.get("counts", {}),
            "issues": detail.get("issues", []),
            "run_error": detail.get("error"),
            "run_time": settings.schedule.run_time.strftime("%H:%M"),
            "timezone": settings.schedule.timezone,
            "refresh": last is not None and last["status"] == "running",
        })

    @app.post("/run")
    def run_now() -> Response:
        trigger_run()
        return _redirect("/run", notice="run-started")

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request) -> Response:
        return _render(request, "admin_settings.html", "settings", {
            "has_key": auth.has_api_key(settings.data_dir),
            "alerts_on": alerts.is_configured(settings),
            "has_password": auth.load_password_hash(settings.data_dir) is not None,
            "min_password": auth.MIN_PASSWORD_LENGTH,
            "settings": settings,
        })

    @app.post("/settings/api-key")
    def set_key(key: str = Form(...)) -> Response:
        key = key.strip()
        if not key:
            return _redirect("/settings", error="empty-key")
        auth.save_api_key(settings.data_dir, key)
        return _redirect("/settings", notice="key-saved")

    @app.post("/settings/password")
    def set_site_password(password: str = Form(...), repeat: str = Form(...)) -> Response:
        if not secrets.compare_digest(password.encode(), repeat.encode()):
            return _redirect("/settings", error="password-mismatch")
        try:
            auth.set_password(settings.data_dir, password)
        except ValueError:
            return _redirect("/settings", error="password-short")
        return _redirect("/settings", notice="password-saved")

    @app.post("/settings/test-alert")
    def test_alert() -> Response:
        if not alerts.is_configured(settings):
            return _redirect("/settings", error="alerts-off")
        sent = alerts.send(settings, "Press Digest test", "Alerts are working.")
        return _redirect("/settings", notice="alert-sent" if sent else "alert-failed")

    @app.get("/logs", response_class=HTMLResponse)
    def logs(request: Request) -> Response:
        text = _tail(settings.data_dir / "pressdigest.log", LOG_LINES)
        return _render(request, "admin_logs.html", "logs", {"log_text": text})

    return app


def start_admin(settings: Settings, database: db.Database, trigger_run: Callable[[], None],
                browser_lock: threading.Lock) -> None:
    """Serve the control page in a background thread of the main process."""
    import uvicorn

    app = create_admin_app(settings, database, trigger_run, browser_lock)
    config = uvicorn.Config(app, host=LOOPBACK, port=settings.admin.port, log_level="warning")
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    threading.Thread(target=server.run, name="admin-site", daemon=True).start()
    log.info("control page at http://localhost:%s", settings.admin.port)
