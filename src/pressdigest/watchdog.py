"""Independent health check, run hourly by the operating system's scheduler.

It runs as its own short-lived process, so it still works when the server has
crashed or hung. It checks that:

1. the server answers on this machine,
2. the daily scheduler inside it is still checking in (heartbeat file),
3. today's digest finished within ``alerts.late_hours`` of the run time,
4. no publication needs signing in again, and nothing is stuck waiting.

Problems are emailed once when they start or change, repeated every
``alerts.remind_hours`` while they last, and an "all clear" is sent when they
are resolved. Without email configured, problems are still logged and the
command exits with status 1, which shows in Task Scheduler's history.
"""

from __future__ import annotations

import json
import logging
import smtplib
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

from . import db
from .config import Settings
from .pipeline import today_local
from .scheduler import heartbeat_path, past_run_time

log = logging.getLogger(__name__)

STATE_FILE = "watchdog-state.json"
SMTP_PASSWORD_FILE = "smtp-password.txt"  # noqa: S105 - a file name, not a password
HTTP_TIMEOUT_SECONDS = 10
SMTP_TIMEOUT_SECONDS = 30


@dataclass
class Outcome:
    problems: list[str]
    sent: str | None  # "alert", "reminder", "all-clear" or None


def server_problem(settings: Settings) -> str | None:
    url = f"http://127.0.0.1:{settings.site.port}/healthz"
    try:
        with urllib.request.urlopen(url, timeout=HTTP_TIMEOUT_SECONDS) as response:  # noqa: S310 - fixed local URL
            if response.status == 200:
                return None
            return f"The server answered with HTTP {response.status}."
    except urllib.error.HTTPError as exc:
        if exc.code == 503:
            return "The server is running but its daily schedule has stopped."
        return f"The server answered with HTTP {exc.code}."
    except (urllib.error.URLError, OSError) as exc:
        return f"The server is not responding ({exc})."


def find_problems(settings: Settings, database: db.Database, now: datetime,
                  check_server: bool = True) -> list[str]:
    problems: list[str] = []

    if check_server:
        problem = server_problem(settings)
        if problem:
            problems.append(problem)

    beat = heartbeat_path(settings)
    limit = timedelta(minutes=settings.alerts.heartbeat_minutes)
    try:
        last_beat = datetime.fromisoformat(beat.read_text(encoding="utf-8").strip())
        if now - last_beat > limit:
            problems.append(f"The daily schedule last checked in at {_local(settings, last_beat)}.")
    except (OSError, ValueError):
        problems.append("The daily schedule has never checked in (no heartbeat file).")

    today = today_local(settings, now)
    deadline_passed = past_run_time(
        settings, now - timedelta(hours=settings.alerts.late_hours))
    same_day = today_local(settings, now - timedelta(hours=settings.alerts.late_hours)) == today
    if deadline_passed and same_day:
        if not database.has_completed_run(today):
            run = database.last_run()
            detail = ""
            if run is not None:
                detail = f" Last run: {run['status'].replace('_', ' ')}"
                if run["detail"] and run["status"] == "failed":
                    error = json.loads(run["detail"]).get("error")
                    if error:
                        detail += f" ({error})"
                detail += "."
            problems.append(f"Today's digest has not finished.{detail}")
        else:
            outstanding = database.outstanding_work(today)
            if outstanding["missing_summaries"]:
                problems.append(f"{outstanding['missing_summaries']} stories are still "
                                "waiting for an AI summary.")
            if outstanding["missing_overview"]:
                problems.append("Today's top stories have not been built yet.")

    names = {s.key: s.name for s in settings.sources}
    for key, row in sorted(database.source_health().items()):
        if row["state"] in ("login_required", "blocked") and key in names:
            problems.append(f"{names[key]}: {row['message']}")
    return problems


def run_watchdog(settings: Settings, database: db.Database, *, now: datetime | None = None,
                 check_server: bool = True, send=None) -> Outcome:  # noqa: ANN001 - injectable for tests
    """Check, compare with the last check, and send an email when warranted."""
    now = now or datetime.now(timezone.utc)
    send = send or send_email
    problems = find_problems(settings, database, now, check_server=check_server)
    state_path = settings.data_dir / STATE_FILE
    state = _load_state(state_path)
    previous = state.get("problems", [])
    alerted_at = _parse(state.get("alerted_at"))

    kind: str | None = None
    if problems and problems != previous:
        kind = "alert"
    elif problems and (alerted_at is None
                       or now - alerted_at >= timedelta(hours=settings.alerts.remind_hours)):
        kind = "reminder"
    elif not problems and previous:
        kind = "all-clear"

    for problem in problems:
        log.warning("watchdog: %s", problem)

    sent: str | None = None
    if kind and settings.alerts.enabled:
        subject, body = _compose(settings, kind, problems, previous, now)
        try:
            send(settings, subject, body)
            sent = kind
        except (OSError, smtplib.SMTPException) as exc:
            log.error("watchdog could not send email: %s", exc)

    new_state = {"problems": problems, "checked_at": now.isoformat(timespec="seconds"),
                 "alerted_at": state.get("alerted_at")}
    if sent in ("alert", "reminder"):
        new_state["alerted_at"] = now.isoformat(timespec="seconds")
    elif sent == "all-clear" or (not problems and not settings.alerts.enabled):
        new_state["alerted_at"] = None
    if kind and settings.alerts.enabled and sent is None:
        # Sending failed: keep the old record so the next check tries again.
        new_state["problems"] = previous
    _save_state(state_path, new_state)
    return Outcome(problems, sent)


def send_email(settings: Settings, subject: str, body: str) -> None:
    cfg = settings.alerts
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = cfg.from_address
    message["To"] = ", ".join(cfg.to)
    message.set_content(body)
    context = ssl.create_default_context()
    password = smtp_password(settings.data_dir)
    if cfg.security == "ssl":
        server: smtplib.SMTP = smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port,
                                                timeout=SMTP_TIMEOUT_SECONDS, context=context)
    else:
        server = smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=SMTP_TIMEOUT_SECONDS)
    with server:
        if cfg.security == "starttls":
            server.starttls(context=context)
        if cfg.username:
            server.login(cfg.username, password or "")
        server.send_message(message)


def smtp_password(data_dir: Path) -> str | None:
    path = data_dir / SMTP_PASSWORD_FILE
    return path.read_text(encoding="utf-8").strip() if path.exists() else None


def _compose(settings: Settings, kind: str, problems: list[str], previous: list[str],
             now: datetime) -> tuple[str, str]:
    title = settings.site.title
    when = _local(settings, now)
    if kind == "all-clear":
        lines = [f"{title} is working normally again as of {when}.", "",
                 "Resolved:", *(f"- {p}" for p in previous)]
        return f"{title}: all clear", "\n".join(lines)
    heading = "still needs attention" if kind == "reminder" else "needs attention"
    lines = [f"{title} {heading} ({when}):", "", *(f"- {p}" for p in problems), "",
             "The server retries failed runs on its own. If a publication needs signing in,",
             "run 'pressdigest login' on the server. Details are in data/pressdigest.log."]
    return f"{title} {heading}", "\n".join(lines)


def _local(settings: Settings, moment: datetime) -> str:
    return moment.astimezone(settings.schedule.tz).strftime("%a %d %b %H:%M")


def _parse(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def _load_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    temp.replace(path)
