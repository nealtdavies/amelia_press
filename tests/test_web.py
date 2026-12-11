import re
from datetime import date

import pytest
from fastapi.testclient import TestClient

from pressdigest import auth, db
from pressdigest.web import create_app

DAY = date(2026, 11, 4)
PASSWORD = "correct horse battery"  # noqa: S105 - test-only value


@pytest.fixture
def client(settings, database):
    auth.set_password(settings.data_dir, PASSWORD)
    a = database.add_article(source_key="variety", url="https://variety.com/a/", title="Netflix orders drama",
                             feed_summary=None, published_at=None, digest_date=DAY)
    database.update_article(a, status=db.FULL, summary="Netflix ordered a drama from Jane Smith.",
                            theme="Commissions and Greenlights", claim_type="reported",
                            body_text="Full text mentioning Hidden Name.")
    b = database.add_article(source_key="variety", url="https://variety.com/b/", title="Locked story",
                             feed_summary="Teaser text", published_at=None, digest_date=DAY)
    database.update_article(b, status=db.LOGIN_REQUIRED, error="sign-in or paywall shown")
    database.add_article(source_key="ft", url="https://www.ft.com/content/x", title="FT headline",
                         feed_summary=None, published_at=None, digest_date=DAY, status=db.HEADLINE)
    database.save_overview(DAY, {"top_stories": [
        {"headline": "Netflix drama", "summary": "Ordered.", "article_ids": [a]}]})
    database.set_source_health("variety", "login_required",
                              "sign-in has expired, so some articles could not be read")
    runs = []
    return TestClient(create_app(settings, database, trigger_run=lambda: runs.append(1))), runs


def _csrf(html: str) -> str:
    match = re.search(r'name="csrf" value="([^"]+)"', html)
    assert match
    return match.group(1)


def _login(c: TestClient) -> str:
    token = _csrf(c.get("/login").text)
    r = c.post("/login", data={"password": PASSWORD, "csrf": token}, follow_redirects=False)
    assert r.status_code == 303
    # Signing in starts a fresh session (and a fresh form token), so read the new one.
    fresh = _csrf(c.get(f"/day/{DAY}").text)
    assert fresh != token
    return fresh


def test_requires_login(client) -> None:
    c, _ = client
    for path in ("/", f"/day/{DAY}"):
        r = c.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"


def test_wrong_password_rejected_and_throttled(client) -> None:
    c, _ = client
    token = _csrf(c.get("/login").text)
    for _ in range(5):
        assert c.post("/login", data={"password": "wrong", "csrf": token}).status_code == 401
    assert c.post("/login", data={"password": PASSWORD, "csrf": token}).status_code == 429


def test_login_needs_csrf(client) -> None:
    c, _ = client
    c.get("/login")
    assert c.post("/login", data={"password": PASSWORD, "csrf": "bad"}).status_code == 400


def test_day_page_tabs_and_content(client) -> None:
    c, _ = client
    _login(c)
    top = c.get(f"/day/{DAY}")
    assert top.status_code == 200
    assert "Netflix drama" in top.text and "sign-in has expired" in top.text
    variety = c.get(f"/day/{DAY}?tab=variety").text
    assert "Netflix ordered a drama from Jane Smith." in variety
    assert "Not read (1)" in variety and "Locked story" in variety and "Teaser text" in variety
    assert 'rel="noopener noreferrer"' in variety
    assert "FT headline" in c.get(f"/day/{DAY}?tab=ft").text
    assert c.get(f"/day/{DAY}?tab=unknown").status_code == 200  # falls back to top
    assert c.get("/day/not-a-date").status_code == 404


def test_security_headers(client) -> None:
    c, _ = client
    r = c.get("/login")
    assert r.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]
    assert r.headers["Referrer-Policy"] == "no-referrer"


def test_watchlist_flags_body_and_summary_matches(client) -> None:
    c, _ = client
    token = _login(c)
    for term in ("Jane Smith", "Hidden Name"):
        r = c.post("/watchlist/add", data={"term": term, "csrf": token, "day": DAY.isoformat()},
                   follow_redirects=False)
        assert r.status_code == 303
    page = c.get(f"/day/{DAY}?tab=watchlist").text
    assert "Flagged stories" in page and "Netflix orders drama" in page
    assert "&#9873; Hidden Name" in page and "&#9873; Jane Smith" in page
    # Removing a term
    term_id = re.search(r'/watchlist/(\d+)/delete', page).group(1)
    c.post(f"/watchlist/{term_id}/delete", data={"csrf": token, "day": DAY.isoformat()})
    assert len(re.findall(r'/watchlist/\d+/delete', c.get(f"/day/{DAY}?tab=watchlist").text)) == 1


def test_watchlist_rejects_without_csrf(client) -> None:
    c, _ = client
    _login(c)
    r = c.post("/watchlist/add", data={"term": "X", "csrf": "forged"})
    assert r.status_code == 400


def test_html_is_escaped(client, database) -> None:
    c, _ = client
    database.add_article(source_key="variety", url="https://variety.com/x/",
                         title="<script>alert(1)</script>", feed_summary=None, published_at=None,
                         digest_date=DAY, status=db.HEADLINE)
    _login(c)
    page = c.get(f"/day/{DAY}?tab=variety").text
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;" in page


def test_run_now(client) -> None:
    c, runs = client
    token = _login(c)
    r = c.post("/run-now", data={"csrf": token, "day": DAY.isoformat()}, follow_redirects=False)
    assert r.status_code == 303 and runs == [1]


def test_logout(client) -> None:
    c, _ = client
    token = _login(c)
    c.post("/logout", data={"csrf": token})
    assert c.get(f"/day/{DAY}", follow_redirects=False).status_code == 303


OLDER = date(2026, 11, 3)


def _add_older_day(database) -> None:
    database.add_article(source_key="ft", url="https://www.ft.com/content/old", title="Old FT headline",
                         feed_summary=None, published_at=None, digest_date=OLDER, status=db.HEADLINE)


def test_home_opens_newest_day_and_keeps_tab(client, database) -> None:
    c, _ = client
    _add_older_day(database)
    _login(c)
    r = c.get("/?tab=watchlist", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/day/{DAY}?tab=watchlist"
    r = c.get("/?tab=not-a-tab", follow_redirects=False)
    assert r.headers["location"] == f"/day/{DAY}?tab=top"


def test_latest_button_only_on_older_days(client, database) -> None:
    c, _ = client
    _add_older_day(database)
    _login(c)
    older = c.get(f"/day/{OLDER}?tab=status").text
    assert 'class="latest-button" href="/?tab=status"' in older
    assert "Go to latest: Wed 4 Nov" in older
    assert "latest-button" not in c.get(f"/day/{DAY}").text


def test_newer_notice_is_hidden_until_script_reveals_it(client) -> None:
    c, _ = client
    _login(c)
    html = c.get(f"/day/{DAY}").text
    assert 'id="newer-notice" role="status" hidden' in html
    assert '<script src="/static/refresh.js" defer></script>' in html
    script = c.get("/static/refresh.js")
    assert script.status_code == 200
    # The page must never move by itself while she is reading.
    for call in ("location.", ".reload(", ".assign(", ".replace(", "scrollTo"):
        assert call not in script.text


def test_latest_json_requires_login_and_tracks_runs(client, database) -> None:
    c, _ = client
    assert c.get("/latest.json").status_code == 401
    _login(c)
    first = c.get("/latest.json").json()
    assert first == {"latest": DAY.isoformat(), "version": "none"}
    run_id = database.start_run(DAY, "manual")
    assert c.get("/latest.json").json()["version"] == "none"  # still running
    database.finish_run(run_id, "completed")
    second = c.get("/latest.json").json()
    assert second["version"] not in ("none", first["version"])
    html = c.get(f"/day/{DAY}").text
    assert f'data-version="{second["version"]}"' in html
    assert "Last updated" in html


def test_failed_run_does_not_change_version(client, database) -> None:
    c, _ = client
    _login(c)
    run_id = database.start_run(DAY, "manual")
    database.finish_run(run_id, "failed")
    assert c.get("/latest.json").json()["version"] == "none"
    assert "Not updated yet" in c.get(f"/day/{DAY}").text
