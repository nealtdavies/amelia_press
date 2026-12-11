"""The published site always offers the newest day, and never moves a page by itself."""

from __future__ import annotations

import functools
import http.server
import json
import os
import re
import threading
from datetime import date
from pathlib import Path

import pytest

from pressdigest import db
from pressdigest.export import export_site
from pressdigest.web import PACKAGE_DIR

OLD = date(2026, 11, 26)
NEW = date(2026, 12, 11)


@pytest.fixture
def site(settings, database) -> Path:
    for day, title in ((OLD, "Old story"), (NEW, "New story")):
        article = database.add_article(source_key="variety", url=f"https://variety.com/{day}/",
                                       title=title, feed_summary=None, published_at=None,
                                       digest_date=day)
        database.update_article(article, status=db.FULL, summary=f"{title} summary.",
                                theme="Other", claim_type="reported")
    out = settings.data_dir / "site"
    export_site(settings, database, out)
    return out


def _page(site: Path, day: date, tab: str) -> str:
    return (site / "day" / day.isoformat() / tab / "index.html").read_text(encoding="utf-8")


def test_home_page_is_the_newest_day(site) -> None:
    home = (site / "index.html").read_text(encoding="utf-8")
    assert home == _page(site, NEW, "top")


def test_earlier_day_offers_go_to_latest_on_the_same_tab(site) -> None:
    old = _page(site, OLD, "variety")
    assert "This is an earlier day." in old
    assert f'href="/day/{NEW}/variety/">Go to latest' in old
    assert "This is an earlier day." not in _page(site, NEW, "variety")


def test_latest_json_matches_the_pages(site) -> None:
    info = json.loads((site / "latest.json").read_text(encoding="utf-8"))
    assert info["latest"] == NEW.isoformat()
    for day in (OLD, NEW):
        page = _page(site, day, "top")
        assert f'data-version="{info["version"]}"' in page and 'data-tab="top"' in page
        assert 'id="newer-notice" role="status" hidden' in page


def test_page_script_never_navigates_by_itself() -> None:
    script = (PACKAGE_DIR / "static" / "latest.js").read_text(encoding="utf-8")
    automatic, on_request = script.split("window.pressDigestGoToLatest")
    for call in ("location.", ".reload(", ".assign(", ".replace(", "scrollTo", "scrollIntoView"):
        assert call not in automatic, call
    assert "location.assign(" in on_request  # only when the reader asks


CHROMIUM = "/opt/pw-browsers/chromium"


@pytest.mark.skipif(not os.path.exists(CHROMIUM), reason="needs Chromium")
def test_in_a_real_browser(site) -> None:
    from playwright.sync_api import sync_playwright

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(site))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with sync_playwright() as pw:
            chrome = pw.chromium.launch(executable_path=CHROMIUM)
            try:
                _check_in_browser(chrome, base, site)
            finally:
                chrome.close()
    finally:
        server.shutdown()
        server.server_close()


def _check_in_browser(chrome, base: str, site: Path) -> None:
    page = chrome.new_page(viewport={"width": 390, "height": 500})
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    old_url = f"{base}/day/{OLD}/variety/"
    page.goto(old_url)
    page.wait_for_load_state("networkidle")
    assert page.locator(".older-day .latest-button").is_visible()
    assert not page.locator("#newer-notice").is_visible()  # nothing newer yet

    # New stories are published while the page is open, mid-way down the page.
    info = json.loads((site / "latest.json").read_text(encoding="utf-8"))
    (site / "latest.json").write_text(json.dumps({**info, "version": "newer"}))
    page.evaluate("document.body.style.minHeight = '3000px'; window.scrollTo(0, 400)")
    reading = "document.querySelector('.panel').getBoundingClientRect().top"
    before = page.evaluate(reading)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.locator("#newer-notice").wait_for(state="visible")
    # Nothing the reader is looking at has moved, and the page has not changed.
    assert page.url == old_url and page.evaluate("window.scrollY") == 400
    assert page.evaluate(reading) == before
    assert page.locator("#newer-notice a").get_attribute("href") == f"/day/{NEW}/variety/"

    # "Not now" hides it, and the same update is not offered again.
    page.locator("#newer-notice .dismiss").click()
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_timeout(500)
    assert not page.locator("#newer-notice").is_visible()

    # Refresh, when the reader presses it, opens the newest day on the same tab.
    page.evaluate("window.scrollTo(0, 0)")
    page.locator("button.refresh").click()
    page.wait_for_url(f"{base}/day/{NEW}/variety/")
    assert "New story" in page.content()
    assert not errors, errors


def test_go_to_latest_is_not_shown_when_viewing_the_latest(site) -> None:
    assert not re.search(r"Go to latest", _page(site, NEW, "top"))
