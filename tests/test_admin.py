import threading
import time
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from pressdigest import admin, auth
from pressdigest.browser import Page
from tests.conftest import FakeFetcher, rss

BASE = "http://127.0.0.1:8081"


@pytest.fixture
def parts(settings, database, monkeypatch):
    opened: list[list[str]] = []
    def fake_login(profile, cfg, urls):
        opened.append(urls)
        return True  # the user closed the window

    monkeypatch.setattr(admin.browser, "interactive_login", fake_login)

    fetcher = FakeFetcher({"https://variety.com/feed/": Page(
        url="https://variety.com/feed/", status=200,
        body=rss([("Big news", "https://variety.com/a/")]))})

    @contextmanager
    def fake_fetcher(profile, cfg):
        yield fetcher

    monkeypatch.setattr(admin.browser, "fetcher", fake_fetcher)
    runs: list[int] = []
    app = admin.create_admin_app(settings, database, lambda: runs.append(1), threading.Lock())
    return TestClient(app, base_url=BASE), opened, runs


def _wait_done(client: TestClient, text: str) -> str:
    for _ in range(50):
        body = client.get("/publications").text
        if text in body:
            return body
        time.sleep(0.05)
    raise AssertionError(f"never saw {text!r}")


def test_pages_render(parts) -> None:
    client, _, _ = parts
    for path in ("/publications", "/run", "/settings", "/logs"):
        assert client.get(path).status_code == 200
    page = client.get("/publications").text
    assert "Variety" in page and "Not signed in yet" in page
    assert "No sign-in needed" in page  # the FT is headlines only


def test_rejects_foreign_host(parts) -> None:
    client, _, _ = parts
    r = client.get("/publications", headers={"host": "evil.example:8081"})
    assert r.status_code == 403


def test_rejects_cross_site_posts(parts) -> None:
    client, opened, runs = parts
    r = client.post("/run", headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/publications/variety/signin", headers={"sec-fetch-site": "cross-site"})
    assert r.status_code == 403
    assert runs == [] and opened == []


def test_signin_opens_window_and_records(parts, settings) -> None:
    client, opened, _ = parts
    r = client.post("/publications/variety/signin", follow_redirects=False)
    assert r.status_code == 303
    body = _wait_done(client, "Sign-in saved")
    assert opened == [["https://variety.com/"]]
    assert "Signed in" in body
    assert "variety" in (settings.data_dir / admin.SIGNINS_FILE).read_text()


def test_signin_refused_for_headlines_only(parts) -> None:
    client, opened, _ = parts
    r = client.post("/publications/ft/signin", follow_redirects=False)
    assert "error=no-signin-needed" in r.headers["location"]
    assert opened == []


def test_unknown_publication_is_404(parts) -> None:
    client, _, _ = parts
    assert client.post("/publications/nope/check").status_code == 404


def test_check_feed_reports_result(parts) -> None:
    client, _, _ = parts
    client.post("/publications/variety/check")
    body = _wait_done(client, "feed has 1 usable item")
    assert "Big news" in body


def test_busy_browser_is_reported(settings, database, monkeypatch) -> None:
    lock = threading.Lock()
    app = admin.create_admin_app(settings, database, lambda: None, lock)
    client = TestClient(app, base_url=BASE)
    with lock:
        client.post("/publications/variety/check")
        body = _wait_done(client, "browser is busy")
    assert "Problem" in body


def test_run_now_triggers_run(parts) -> None:
    client, _, runs = parts
    assert client.post("/run", follow_redirects=False).status_code == 303
    assert runs == [1]


def test_set_password_and_key(parts, settings) -> None:
    client, _, _ = parts
    r = client.post("/settings/password", data={"password": "short", "repeat": "short"},
                    follow_redirects=False)
    assert "password-short" in r.headers["location"]
    r = client.post("/settings/password", data={"password": "a long enough one", "repeat": "different one!!"},
                    follow_redirects=False)
    assert "password-mismatch" in r.headers["location"]
    client.post("/settings/password", data={"password": "a long enough one",
                                            "repeat": "a long enough one"})
    stored = auth.load_password_hash(settings.data_dir)
    assert stored and auth.verify_password("a long enough one", stored)

    client.post("/settings/api-key", data={"key": "  sk-test-123  "})
    assert (settings.data_dir / auth.API_KEY_FILE).read_text() == "sk-test-123"
    # The key is never shown back on the page.
    assert "sk-test-123" not in client.get("/settings").text


def test_logs_page_shows_tail(parts, settings) -> None:
    client, _, _ = parts
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    (settings.data_dir / "pressdigest.log").write_text("line one\nline two\n")
    assert "line two" in client.get("/logs").text
