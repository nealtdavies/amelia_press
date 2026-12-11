"""Tells the operator when something needs attention (a publication signed out, a run failing).

Messages go to a phone through ntfy (https://ntfy.sh): install the free ntfy app, subscribe to
the private topic named in config.yaml, and notifications arrive with a button to the control
page. The message holds only a publication name, never article text or credentials.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from . import db
from .config import Settings

log = logging.getLogger(__name__)

STATE_FILE = "alerts.json"
REMIND_AFTER = timedelta(hours=24)

_PROBLEM_TEXT = {
    "login_required": "signed out. Sign in again",
    "blocked": "refused access",
    "error": "could not be read",
}


def is_configured(settings: Settings) -> bool:
    return bool(settings.notify.ntfy_topic)


def send(settings: Settings, title: str, message: str, *, urgent: bool = False) -> bool:
    """Send one push notification. Never raises; returns whether it was accepted."""
    if not is_configured(settings):
        return False
    cfg = settings.notify
    headers = {
        "Title": title,
        "Priority": "high" if urgent else "default",
        "Tags": "warning" if urgent else "information_source",
        "Click": cfg.control_url,
        "Actions": f"view, Open control page, {cfg.control_url}",
    }
    url = f"{cfg.ntfy_server.rstrip('/')}/{cfg.ntfy_topic}"
    # Same switch as the upload: a filter that re-signs HTTPS breaks certificate checks.
    verify = not settings.site.publish_skip_tls_check
    try:
        response = httpx.post(url, content=message.encode("utf-8"), headers=headers,
                              timeout=20, verify=verify)
        response.raise_for_status()
    except (httpx.HTTPError, OSError) as exc:
        log.warning("could not send notification: %s", exc)
        return False
    return True


def _load(path: Path) -> dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def source_problems(settings: Settings, database: db.Database) -> dict[str, str]:
    """Publications that are enabled but not working, as {key: state}."""
    health = database.source_health()
    problems = {}
    for source in settings.enabled_sources():
        row = health.get(source.key)
        if row is not None and row["state"] in _PROBLEM_TEXT:
            problems[source.key] = row["state"]
    return problems


def notify_problems(settings: Settings, database: db.Database,
                    now: datetime | None = None) -> bool:
    """Send one message about problems not already reported in the last 24 hours."""
    if not is_configured(settings):
        return False
    now = now or datetime.now(timezone.utc)
    path = settings.data_dir / STATE_FILE
    sent = _load(path)
    problems = source_problems(settings, database)

    # Forget fixed problems, so a later relapse is reported straight away.
    sent = {k: v for k, v in sent.items() if k in {f"{key}:{state}" for key, state in problems.items()}}
    fresh = []
    for key, state in problems.items():
        last = sent.get(f"{key}:{state}")
        if last is None or now - datetime.fromisoformat(last) >= REMIND_AFTER:
            fresh.append((key, state))
    if not fresh:
        _save(path, sent)
        return False

    names = {s.key: s.name for s in settings.sources}
    lines = [f"{names.get(key, key)}: {_PROBLEM_TEXT[state]}" for key, state in fresh]
    ok = send(settings, "Press Digest needs attention",
              "\n".join(lines) + "\n\nOpen the control page on the server PC to fix it.",
              urgent=True)
    if ok:
        for key, state in fresh:
            sent[f"{key}:{state}"] = now.isoformat(timespec="seconds")
    _save(path, sent)
    return ok


def _save(path: Path, data: dict[str, str]) -> None:
    try:
        path.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        log.warning("could not save alert state")
