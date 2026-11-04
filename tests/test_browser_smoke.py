"""Real-browser check against a local web server (no internet needed).

Skipped automatically when no Chromium is available.
"""

from __future__ import annotations

import os
import threading
from datetime import date, datetime, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from conftest import FakeSummariser, article_html, make_settings, rss

from pressdigest import browser, db
from pressdigest.pipeline import run_digest

CHROME = os.environ.get("PRESSDIGEST_TEST_CHROME", "/opt/pw-browsers/chromium-1243/chrome-linux64/chrome")

pytestmark = pytest.mark.skipif(not Path(CHROME).exists(), reason="no Chromium for smoke test")


@pytest.fixture
def site(tmp_path: Path):
    root = tmp_path / "site"
    root.mkdir()
    now = datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(root)))
    base = f"http://127.0.0.1:{server.server_address[1]}"
    (root / "index.html").write_text(
        '<html><head><link rel="alternate" type="application/rss+xml" href="/feed.xml"></head></html>')
    (root / "feed.xml").write_text(rss([("Local story", f"{base}/story.html"),
                                        ("Missing story", f"{base}/missing.html")], pub_date=now))
    (root / "story.html").write_text(article_html(80))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield base
    server.shutdown()


def test_end_to_end_with_real_browser(tmp_path: Path, site: str) -> None:
    settings = make_settings(
        tmp_path,
        browser={"executable_path": CHROME, "delay_seconds": 2, "page_timeout_seconds": 20},
        sources=[{"key": "local", "name": "Local", "homepage": f"{site}/", "discovery": "auto",
                  "allowed_domains": ["127.0.0.1"], "min_words": 20}],
    )
    database = db.Database(settings.db_path)
    try:
        detail = run_digest(settings, database,
                            lambda: browser.fetcher(settings.profile_dir, settings.browser),
                            FakeSummariser(), digest_date=date(2026, 11, 4))
        by_title = {a.title: a for a in database.articles_for_date(date(2026, 11, 4))}
        assert by_title["Local story"].status == db.FULL
        assert by_title["Local story"].summary == "Summary of Local story."
        assert by_title["Missing story"].status == db.FAILED
        assert detail["counts"] == {db.FULL: 1, db.FAILED: 1}
        assert settings.profile_dir.exists()  # persistent profile created
    finally:
        database.close()
