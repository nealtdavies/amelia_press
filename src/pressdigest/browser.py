"""The app's own browser, with one persistent profile that keeps sign-ins.

The reader signs in to each publication once with ``pressdigest login``; the
same profile is then reused, headless, by the daily run. Pages are loaded one
at a time with a fixed pause between them.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from playwright.sync_api import BrowserContext, sync_playwright
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from . import liveness
from .config import BrowserConfig

log = logging.getLogger(__name__)

# A sign-in window holds the shared browser profile, which the scheduled runs also need.
# It closes itself after this long, so a window left open cannot stop the daily updates.
SIGNIN_WINDOW_MINUTES = 15


@dataclass(frozen=True)
class Page:
    url: str           # final URL after redirects
    status: int | None
    body: str


class Fetcher(Protocol):
    """What the pipeline needs from a browser. Lets tests supply a fake."""

    def get_page(self, url: str) -> Page: ...

    def get_raw(self, url: str) -> Page: ...


class BrowserFetcher:
    def __init__(self, context: BrowserContext, cfg: BrowserConfig) -> None:
        self._context = context
        self._cfg = cfg
        self._last_request = 0.0

    def _pace(self) -> None:
        wait = self._cfg.delay_seconds - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()

    def get_page(self, url: str) -> Page:
        """Load a page in the browser and return its rendered HTML."""
        self._pace()
        liveness.beat("page load")
        page = self._context.new_page()
        try:
            response = page.goto(
                url,
                wait_until="domcontentloaded",
                timeout=self._cfg.page_timeout_seconds * 1000,
            )
            # Some pages never go idle; the DOM is already loaded, so carry on.
            with suppress(PlaywrightError):
                page.wait_for_load_state("networkidle", timeout=10_000)
            return Page(url=page.url, status=response.status if response else None,
                        body=page.content())
        finally:
            page.close()

    def get_raw(self, url: str) -> Page:
        """Fetch a resource (such as a feed) with the browser's own session."""
        self._pace()
        liveness.beat("feed fetch")
        response = self._context.request.get(
            url, timeout=self._cfg.page_timeout_seconds * 1000
        )
        return Page(url=response.url, status=response.status, body=response.text())


@contextmanager
def open_browser(profile_dir: Path, cfg: BrowserConfig, *, headless: bool | None = None
                 ) -> Iterator[BrowserContext]:
    """Open the persistent browser profile. Only one process may use it at a time."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=cfg.headless if headless is None else headless,
            executable_path=cfg.executable_path or None,
            viewport={"width": 1366, "height": 900},
        )
        try:
            yield context
        finally:
            # Already closed if, for example, the user closed the window.
            with suppress(PlaywrightError):
                context.close()


@contextmanager
def fetcher(profile_dir: Path, cfg: BrowserConfig) -> Iterator[BrowserFetcher]:
    with open_browser(profile_dir, cfg) as context:
        yield BrowserFetcher(context, cfg)


def interactive_login(profile_dir: Path, cfg: BrowserConfig, urls: list[str],
                      minutes: float = SIGNIN_WINDOW_MINUTES) -> bool:
    """Open a visible browser on each sign-in page and wait until it is closed.

    Returns False if the window was still open after ``minutes`` and was closed
    automatically. Sign-ins completed before then are kept: the profile saves them as
    they happen.
    """
    with open_browser(profile_dir, cfg, headless=False) as context:
        pages = context.pages
        for index, url in enumerate(urls):
            page = pages[0] if index == 0 and pages else context.new_page()
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            except PlaywrightError as exc:
                log.warning("could not open %s: %s", url, exc)
        print("Sign in to each publication in the browser window, then close the window. "
              f"It closes by itself after {minutes:g} minutes.")
        # Closing the browser window closes the persistent context.
        try:
            context.wait_for_event("close", timeout=minutes * 60_000)
        except PlaywrightTimeout:
            log.warning("sign-in window left open for %g minutes; closing it", minutes)
            return False  # open_browser closes the context on the way out
        return True
