import socket
from datetime import date, datetime, timedelta, timezone

import pytest
from conftest import make_settings

from pressdigest.scheduler import heartbeat_path
from pressdigest.watchdog import find_problems, run_watchdog

DAY = date(2026, 11, 4)
# 10:00 in London: 3.5 hours after the 06:30 run time, past the 3-hour deadline.
LATE = datetime(2026, 11, 4, 10, 0, tzinfo=timezone.utc)


@pytest.fixture
def alert_settings(tmp_path):
    return make_settings(tmp_path, alerts={
        "enabled": True, "smtp_host": "smtp.example.com", "from_address": "digest@example.com",
        "to": ["operator@example.com"]})


@pytest.fixture
def alert_db(alert_settings):
    from pressdigest import db
    database = db.Database(alert_settings.db_path)
    yield database
    database.close()


def _beat(settings, when: datetime) -> None:
    path = heartbeat_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(when.isoformat(), encoding="utf-8")


def _complete_today(database) -> None:
    run_id = database.start_run(DAY, "scheduled")
    database.finish_run(run_id, "completed")


def test_healthy_day_has_no_problems(alert_settings, alert_db) -> None:
    _beat(alert_settings, LATE - timedelta(minutes=1))
    _complete_today(alert_db)
    assert find_problems(alert_settings, alert_db, LATE, check_server=False) == []


def test_detects_stopped_scheduler_and_late_digest(alert_settings, alert_db) -> None:
    _beat(alert_settings, LATE - timedelta(hours=2))
    run_id = alert_db.start_run(DAY, "scheduled")
    alert_db.finish_run(run_id, "failed", {"error": "APIConnectionError: Connection error."})
    problems = find_problems(alert_settings, alert_db, LATE, check_server=False)
    assert any("last checked in" in p for p in problems)
    assert any("has not finished" in p and "APIConnectionError" in p for p in problems)


def test_not_late_before_deadline(alert_settings, alert_db) -> None:
    early = datetime(2026, 11, 4, 8, 0, tzinfo=timezone.utc)  # 1.5 h after run time
    _beat(alert_settings, early)
    assert find_problems(alert_settings, alert_db, early, check_server=False) == []


def test_flags_expired_sign_in(alert_settings, alert_db) -> None:
    _beat(alert_settings, LATE)
    _complete_today(alert_db)
    alert_db.set_source_health("variety", "login_required",
                               "sign-in has expired, so some articles could not be read")
    assert find_problems(alert_settings, alert_db, LATE, check_server=False) == [
        "Variety: sign-in has expired, so some articles could not be read"]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_server_down_is_reported(alert_settings, alert_db) -> None:
    # Nothing listens on a just-freed port, so the check must fail cleanly.
    alert_settings.site.port = _free_port()
    _beat(alert_settings, LATE)
    _complete_today(alert_db)
    problems = find_problems(alert_settings, alert_db, LATE, check_server=True)
    assert len(problems) == 1 and "not responding" in problems[0]


def test_alert_once_remind_daily_then_all_clear(alert_settings, alert_db) -> None:
    sent: list[str] = []

    def send(_settings, subject, body) -> None:  # noqa: ANN001
        sent.append(subject)
        assert "pressdigest login" in body or "all clear" in subject

    _beat(alert_settings, LATE)
    _complete_today(alert_db)
    alert_db.set_source_health("puck", "blocked", "x")  # not a configured source: ignored
    alert_db.set_source_health("variety", "login_required", "sign-in has expired")

    now = LATE
    assert run_watchdog(alert_settings, alert_db, now=now, check_server=False, send=send).sent == "alert"
    for _ in range(5):  # hourly checks, same problem: no repeat emails
        now += timedelta(hours=1)
        _beat(alert_settings, now)
        assert run_watchdog(alert_settings, alert_db, now=now, check_server=False, send=send).sent is None
    now = LATE + timedelta(hours=24)
    _beat(alert_settings, now)
    run_id = alert_db.start_run(date(2026, 11, 5), "scheduled")
    alert_db.finish_run(run_id, "completed")
    assert run_watchdog(alert_settings, alert_db, now=now, check_server=False,
                        send=send).sent == "reminder"

    alert_db.set_source_health("variety", "ok")
    now += timedelta(hours=1)
    _beat(alert_settings, now)
    assert run_watchdog(alert_settings, alert_db, now=now, check_server=False,
                        send=send).sent == "all-clear"
    assert sent == ["Press Digest needs attention", "Press Digest still needs attention",
                    "Press Digest: all clear"]


def test_failed_send_is_retried_next_check(alert_settings, alert_db) -> None:
    calls = {"n": 0}

    def flaky_send(*_args) -> None:  # noqa: ANN002
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("mail server unreachable")

    _beat(alert_settings, LATE)
    _complete_today(alert_db)
    alert_db.set_source_health("variety", "login_required", "sign-in has expired")
    assert run_watchdog(alert_settings, alert_db, now=LATE, check_server=False,
                        send=flaky_send).sent is None
    assert run_watchdog(alert_settings, alert_db, now=LATE + timedelta(hours=1),
                        check_server=False, send=flaky_send).sent == "alert"


def test_alerts_need_complete_settings(tmp_path) -> None:
    with pytest.raises(ValueError, match="smtp_host"):
        make_settings(tmp_path, alerts={"enabled": True})


class FakeSMTP:
    instances: list["FakeSMTP"] = []

    def __init__(self, host, port, timeout) -> None:  # noqa: ANN001
        self.host, self.port, self.timeout = host, port, timeout
        self.steps: list[str] = []
        self.message = None
        FakeSMTP.instances.append(self)

    def __enter__(self):  # noqa: ANN204
        return self

    def __exit__(self, *exc) -> None:  # noqa: ANN002
        self.steps.append("quit")

    def starttls(self, context) -> None:  # noqa: ANN001
        self.steps.append("starttls")

    def login(self, user, password) -> None:  # noqa: ANN001
        self.steps.append(f"login:{user}:{password}")

    def send_message(self, message) -> None:  # noqa: ANN001
        self.steps.append("send")
        self.message = message


def test_send_email_uses_starttls_and_saved_password(alert_settings, monkeypatch) -> None:
    from pressdigest import auth
    from pressdigest.watchdog import SMTP_PASSWORD_FILE, send_email

    alert_settings.alerts.username = "digest@example.com"
    auth._write_private(alert_settings.data_dir / SMTP_PASSWORD_FILE, "app-password\n")
    FakeSMTP.instances.clear()
    monkeypatch.setattr("pressdigest.watchdog.smtplib.SMTP", FakeSMTP)
    send_email(alert_settings, "Subject line", "Body text")
    [smtp] = FakeSMTP.instances
    assert (smtp.host, smtp.port) == ("smtp.example.com", 587)
    assert smtp.steps == ["starttls", "login:digest@example.com:app-password", "send", "quit"]
    assert smtp.message["To"] == "operator@example.com"
    assert smtp.message.get_content().strip() == "Body text"
