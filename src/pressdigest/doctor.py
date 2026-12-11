"""``pressdigest doctor``: checks everything this app depends on, with a fix for each failure.

Run it on any new machine before trusting it. It makes no changes.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import httpx

from . import auth, db
from .config import Settings
from .publish import wrangler_command, wrangler_env

Result = tuple[bool, str]


def _reach(url: str, verify: bool) -> Result:
    try:
        httpx.get(url, timeout=15, verify=verify, follow_redirects=False)
        return True, ""
    except httpx.HTTPError as exc:
        return False, str(exc)


def _network(url: str, name: str) -> Result:
    ok, err = _reach(url, verify=True)
    if ok:
        return True, f"{name} reachable"
    ok2, _ = _reach(url, verify=False)
    if ok2 and "CERTIFICATE" in err.upper():
        return False, (f"{name}: a network filter is re-signing HTTPS (certificate not trusted). "
                       "Ask IT for the filter's root certificate. For Cloudflare uploads you can "
                       "set site.publish_skip_tls_check: true")
    return False, f"{name} not reachable ({err[:120]})"


def _wrangler(settings: Settings, *args: str) -> tuple[int, str]:
    base = wrangler_command()
    if base is None:
        return 127, "npx not found"
    try:
        done = subprocess.run([*base, *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=180,
                              stdin=subprocess.DEVNULL, env=wrangler_env(settings),
                              cwd=settings.data_dir, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)
    return done.returncode, ((done.stdout or "") + (done.stderr or "")).strip()


def run_checks(settings: Settings, database: db.Database) -> list[tuple[str, Result]]:
    results: list[tuple[str, Result]] = []

    def check(name: str, fn: Callable[[], Result]) -> None:
        try:
            results.append((name, fn()))
        except Exception as exc:  # noqa: BLE001 - a broken check is itself a finding
            results.append((name, (False, f"check crashed: {exc}")))

    check("Python", lambda: (sys.version_info >= (3, 11), f"version {sys.version.split()[0]}"))
    has_node = wrangler_command() is not None
    results.append(("Node.js (needed to upload)",
                    (has_node, "found" if has_node else "not installed: install Node.js LTS from nodejs.org")))

    def browser_ok() -> Result:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            path = Path(p.chromium.executable_path)
        return path.exists(), ("browser installed" if path.exists()
                               else "run: python -m playwright install chromium")
    check("Browser for reading publications", browser_ok)

    has_key = auth.has_api_key(settings.data_dir)
    results.append(("OpenAI key", (has_key, "saved" if has_key
                                   else "missing: run 'pressdigest set-api-key'")))
    check("OpenAI reachable", lambda: _network("https://api.openai.com/v1/models", "OpenAI"))
    check("Cloudflare reachable",
          lambda: _network("https://api.cloudflare.com/client/v4/ips", "Cloudflare"))

    if settings.site.publish_project:
        def login() -> Result:
            code, out = _wrangler(settings, "whoami")
            low = out.lower()
            if "not authenticated" in low or "not logged in" in low:
                return False, ("Cloudflare access is not set up on this machine. Best fix: create an "
                               "API token (see docs/MOVING.md), then run 'pressdigest set-cloudflare-token'")
            if code != 0:
                # A Pages-only token cannot read user details, so whoami can fail even though
                # uploads work. The project check below is the real test.
                tail = " ".join(out.split())[-200:]
                pages_code, pages_out = _wrangler(settings, "pages", "project", "list")
                if pages_code == 0:
                    return True, "token accepted (it can manage Pages)"
                return False, f"Cloudflare refused the token: {' '.join(pages_out.split())[-200:] or tail}"
            return True, "signed in to Cloudflare"
        check("Cloudflare access", login)

        def project() -> Result:
            code, out = _wrangler(settings, "pages", "project", "list")
            found = settings.site.publish_project in out
            return code == 0 and found, ("project found" if found else
                                         f"project '{settings.site.publish_project}' not found in this account")
        check("Pages project", project)

        def protected() -> Result:
            url = f"https://{settings.site.publish_branch}.{settings.site.publish_project}.pages.dev/"
            try:
                r = httpx.get(url, timeout=20, follow_redirects=False,
                              verify=not settings.site.publish_skip_tls_check)
            except httpx.HTTPError as exc:
                return False, f"could not check {url}: {str(exc)[:100]}"
            location = r.headers.get("location", "")
            if r.status_code in (301, 302, 303, 307) and "cloudflareaccess.com" in location:
                return True, "the public address asks for an email login"
            return False, f"{url} is NOT behind the login (HTTP {r.status_code}); it may be public"
        check("Site is login-protected", protected)
    else:
        results.append(("Cloudflare upload", (False, "site.publish_project is not set in config.yaml")))

    if settings.notify.ntfy_topic:
        check("Alerts server reachable", lambda: _network(settings.notify.ntfy_server, "ntfy"))
    else:
        results.append(("Phone alerts", (False, "not set up (notify.ntfy_topic)")))

    health = database.source_health()
    for source in settings.enabled_sources():
        row = health.get(source.key)
        state = row["state"] if row else "not run yet"
        results.append((f"Publication: {source.name}", (state in ("ok", "not run yet"), state)))
    return results
