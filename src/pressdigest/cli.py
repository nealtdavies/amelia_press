"""Command-line entry point: ``pressdigest <command>``."""

from __future__ import annotations

import argparse
import getpass
import logging
import os
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import alerts, auth, browser, db
from .config import DEFAULT_CONFIG_PATH, Settings, load_settings
from .checks import check_source
from .pipeline import RunAlreadyInProgress, run_digest, today_local

log = logging.getLogger("pressdigest")

API_KEY_FILE = auth.API_KEY_FILE


def _setup_logging(settings: Settings, verbose: bool) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        logging.StreamHandler(),
        RotatingFileHandler(settings.data_dir / "pressdigest.log", maxBytes=2_000_000,
                            backupCount=5, encoding="utf-8"),
    ]
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
    )
    # Third-party libraries can log request details; keep them quiet.
    for noisy in ("httpx", "httpcore", "openai", "trafilatura"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _ensure_api_key(settings: Settings) -> None:
    """Use OPENAI_API_KEY from the environment, or the key saved with set-api-key."""
    if os.environ.get("OPENAI_API_KEY"):
        return
    path = settings.data_dir / API_KEY_FILE
    if path.exists():
        os.environ["OPENAI_API_KEY"] = path.read_text(encoding="utf-8").strip()
        return
    raise SystemExit("No OpenAI API key. Run 'pressdigest set-api-key' or set OPENAI_API_KEY.")


def _summariser(settings: Settings):  # noqa: ANN202 - import kept local to speed up other commands
    from .summarise import OpenAISummariser

    _ensure_api_key(settings)
    return OpenAISummariser(settings.ai)


class _LazySummariser:
    """Creates the Claude client on first use, so the server can start before an API key
    exists. The key can then be added on the control page, with no restart."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._real = None

    def _get(self):  # noqa: ANN202
        if self._real is None:
            try:
                self._real = _summariser(self._settings)
            except SystemExit as exc:
                raise RuntimeError(str(exc)) from None
        return self._real

    def summarise_article(self, **kwargs):  # noqa: ANN003, ANN201
        return self._get().summarise_article(**kwargs)

    def overview(self, items, limit):  # noqa: ANN001, ANN201
        return self._get().overview(items, limit)


# A sign-in window holds the browser for at most browser.SIGNIN_WINDOW_MINUTES, so a run
# that has waited longer than this gives up and is retried by the scheduler.
BROWSER_WAIT_MINUTES = browser.SIGNIN_WINDOW_MINUTES + 5


class BrowserBusy(RuntimeError):
    """The shared browser stayed in use (a sign-in window or check) for too long."""


def _open_fetcher(settings: Settings, lock: threading.Lock | None = None):  # noqa: ANN202
    """Opens the shared browser profile. The lock stops the admin site opening a
    sign-in window while a run is using the same profile (only one may at a time).
    A run never waits for it indefinitely."""
    @contextmanager
    def _open() -> Iterator[browser.BrowserFetcher]:
        if lock is None:
            with browser.fetcher(settings.profile_dir, settings.browser) as fetch:
                yield fetch
            return
        if not lock.acquire(timeout=BROWSER_WAIT_MINUTES * 60):
            raise BrowserBusy(f"the browser was busy for over {BROWSER_WAIT_MINUTES} minutes "
                              "(a sign-in window or check was open)")
        try:
            with browser.fetcher(settings.profile_dir, settings.browser) as fetch:
                yield fetch
        finally:
            lock.release()

    return _open


def _prepare_database(settings: Settings) -> db.Database:
    database = db.Database(settings.db_path)
    interrupted = database.mark_interrupted_runs()
    stale = database.fail_stale_pending()
    if interrupted or stale:
        log.info("tidied up after previous shutdown: %s run(s), %s article(s)", interrupted, stale)
    return database


# Commands --------------------------------------------------------------------

def cmd_set_password(settings: Settings, _: argparse.Namespace) -> int:
    first = getpass.getpass("New site password (at least 12 characters): ")
    second = getpass.getpass("Repeat password: ")
    if first != second:
        print("Passwords did not match.", file=sys.stderr)
        return 1
    try:
        auth.set_password(settings.data_dir, first)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    print("Site password saved.")
    return 0


def cmd_set_api_key(settings: Settings, _: argparse.Namespace) -> int:
    key = getpass.getpass("OpenAI API key: ").strip()
    if not key:
        print("No key entered.", file=sys.stderr)
        return 1
    auth.save_api_key(settings.data_dir, key)
    print("API key saved (readable only by this user account).")
    return 0


def cmd_login(settings: Settings, args: argparse.Namespace) -> int:
    chosen = [s for s in settings.enabled_sources()
              if s.mode == "full" and (not args.sources or s.key in args.sources)]
    if not chosen:
        print("No matching publications.", file=sys.stderr)
        return 1
    urls = [s.login_url or s.homepage for s in chosen]
    print("Opening:", ", ".join(s.name for s in chosen))
    # Several sites at once, run by hand, so allow longer than the control page's window.
    if not browser.interactive_login(settings.profile_dir, settings.browser, urls, minutes=60):
        print("The window was open for an hour, so it was closed. Sign-ins completed before "
              "then are kept.")
    print("Browser closed. Sign-ins are saved in", settings.profile_dir)
    return 0


def cmd_check_sources(settings: Settings, _: argparse.Namespace) -> int:
    """Check each publication's feed or listing page, and suggest feeds the site advertises."""
    failures = 0
    with browser.fetcher(settings.profile_dir, settings.browser) as fetch:
        for source in settings.sources:
            label = f"{source.name} [{source.key}]" + ("" if source.enabled else " (disabled)")
            result = check_source(source, fetch)
            failures += not result.ok
            print(f"{'OK   ' if result.ok else 'FAIL '} {label}: {result.summary}")
            for line in result.details:
                print(f"      {line}")
    return 1 if failures else 0


def cmd_run(settings: Settings, _: argparse.Namespace) -> int:
    database = _prepare_database(settings)
    try:
        detail = run_digest(settings, database, _open_fetcher(settings), _summariser(settings),
                            trigger="manual")
    except RunAlreadyInProgress as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        database.close()
    print("Run finished:", detail["counts"])
    for issue in detail["issues"]:
        print("  issue:", issue)
    return 0


STALL_CHECK_SECONDS = 60
STALL_EXIT_CODE = 3


def _start_stall_watch(settings: Settings, scheduler: object) -> None:
    """Restart the server if it stops making progress.

    Every step of a run has its own time limit, so a long silence (``liveness.STALL_LIMIT``)
    or a dead scheduler means something is stuck. The process then exits, and
    'Start Press Digest.bat' starts it again 15 seconds later. Nothing is lost: the
    database records every finished step, and the next start tidies up the interrupted run.
    """
    from . import liveness

    def _watch() -> None:
        while True:
            time.sleep(STALL_CHECK_SECONDS)
            seconds, last = liveness.silence()
            dead = not scheduler.is_alive()  # type: ignore[attr-defined]
            if not dead and seconds <= liveness.STALL_LIMIT.total_seconds():
                continue
            reason = ("the scheduler stopped" if dead
                      else f"no progress for {int(seconds // 60)} minutes (last step: {last})")
            log.critical("restarting the server: %s", reason)
            alerts.send(settings, "Press Digest restarted itself",
                        f"It was stuck ({reason}), so it restarted. No action is needed "
                        "unless this keeps happening.")
            logging.shutdown()
            os._exit(STALL_EXIT_CODE)

    threading.Thread(target=_watch, name="stall-watch", daemon=True).start()


def cmd_serve(settings: Settings, _: argparse.Namespace) -> int:
    import uvicorn

    from .scheduler import DailyScheduler
    from .web import create_app

    from . import BUILD

    log.info("Press Digest build %s starting", BUILD)
    if auth.load_password_hash(settings.data_dir) is None:
        print("No site password yet: set one on the control page "
              f"(http://localhost:{settings.admin.port}/settings).")
    summariser = _LazySummariser(settings)
    database = _prepare_database(settings)
    browser_lock = threading.Lock()
    open_fetcher = _open_fetcher(settings, browser_lock)

    # True while the website on Cloudflare is behind the local data (new stories, or a failed upload).
    publish_due = {"value": True}
    # True when the last full run could not reach any publication (an internet or wider
    # outage), so a retry must repeat the whole run, not only the upload.
    # Also True at start-up when collected stories still need their publish date checked
    # (the first start after the update that added it), so old news is tidied straight away.
    from .pipeline import RECHECK_DAYS

    rerun_needed = {"value": bool(database.undated_to_check(
        today_local(settings) - timedelta(days=RECHECK_DAYS), 1))}

    def content_signature(day: date) -> tuple[object, ...]:
        """Changes whenever anything shown on the site for ``day`` changes."""
        articles = database.articles_for_date(day)
        return (tuple((a.id, a.status, a.summary) for a in articles),
                repr(database.overview(day)))

    def publish_site() -> bool:
        from .publish import is_configured, publish

        if not is_configured(settings):
            publish_due["value"] = False  # nothing to upload to
            return True
        if not publish_due["value"]:
            return True
        result = publish(settings, database)
        (log.info if result.ok else log.warning)("publish: %s", result.message)
        if result.ok:
            publish_due["value"] = False
        return result.ok

    def run_and_publish(trigger: str) -> bool:
        """One run, then an upload if anything changed. False if anything needs retrying."""
        day = today_local(settings)
        before = content_signature(day)
        rerun_needed["value"] = True  # until this run finishes
        try:
            detail = run_digest(settings, database, open_fetcher, summariser, trigger=trigger)
        finally:
            alerts.notify_problems(settings, database)
        rerun_needed["value"] = bool(detail.get("all_unreachable"))
        if content_signature(day) != before:
            publish_due["value"] = True
        published = publish_site()
        return published and not rerun_needed["value"]

    def scheduled_run() -> bool:
        if not auth.has_api_key(settings.data_dir):
            log.warning("scheduled run skipped: no OpenAI API key yet (add one on the control page)")
            return True
        return run_and_publish("scheduled")

    def retry_step() -> bool:
        """Repeat only what failed: the whole run after an outage, otherwise the upload."""
        if rerun_needed["value"]:
            return scheduled_run()
        return publish_site()

    def manual_run() -> None:
        def _target() -> None:
            try:
                publish_due["value"] = True
                run_and_publish("manual")
            except RunAlreadyInProgress:
                log.info("manual run skipped: a run is already in progress")
            except Exception:
                log.exception("manual run failed")

        threading.Thread(target=_target, name="manual-run", daemon=True).start()

    def failing(failures: int) -> None:
        alerts.send(settings, "Press Digest is not updating",
                    f"The last {failures} attempts failed. It keeps trying every hour and will "
                    "recover by itself when the problem clears. To look now, open the control "
                    "page on the server PC and check the Logs tab.", urgent=True)

    def recovered() -> None:
        alerts.send(settings, "Press Digest is updating again",
                    "The problem has cleared and the website is up to date.")

    scheduler = DailyScheduler(settings, database, scheduled_run, retry=retry_step,
                               needs_retry=lambda: publish_due["value"] or rerun_needed["value"],
                               on_failing=failing, on_recovered=recovered)
    scheduler.start()
    _start_stall_watch(settings, scheduler)
    if settings.admin.enabled:
        from .admin import start_admin

        start_admin(settings, database, manual_run, browser_lock)
    app = create_app(settings, database, trigger_run=manual_run)
    try:
        uvicorn.run(app, host=settings.site.host, port=settings.site.port,
                    proxy_headers=True, forwarded_allow_ips="127.0.0.1", log_level="info")
    finally:
        scheduler.stop()
        database.close()
    return 0


def cmd_export(settings: Settings, _: argparse.Namespace) -> int:
    from .export import export_site
    from .publish import SITE_DIRNAME

    database = _prepare_database(settings)
    try:
        pages = export_site(settings, database, settings.data_dir / SITE_DIRNAME)
    finally:
        database.close()
    print(f"Wrote {pages} pages to {settings.data_dir / SITE_DIRNAME}")
    return 0


def cmd_publish(settings: Settings, _: argparse.Namespace) -> int:
    from .publish import publish

    database = _prepare_database(settings)
    try:
        result = publish(settings, database)
    finally:
        database.close()
    print(result.message)
    return 0 if result.ok else 1


def _node_connect_diagnosis(settings: Settings) -> None:
    """Ask Node itself why it cannot reach Cloudflare, with and without certificate checking."""
    import shutil
    import subprocess

    from .publish import wrangler_env

    node = shutil.which("node")
    if not node:
        print("(diagnosis skipped: node not found)")
        return
    js = ("fetch('https://api.cloudflare.com/client/v4/ips').then(r=>console.log('HTTP '+r.status))"
          ".catch(e=>console.log('ERROR '+e.message+' / '+(e.cause&&(e.cause.code||e.cause.message))))")
    for label, extra in (("with the certificate check", {"NODE_TLS_REJECT_UNAUTHORIZED": "1"}),
                         ("with the check off", {"NODE_TLS_REJECT_UNAUTHORIZED": "0"})):
        env = {**wrangler_env(settings), **extra}
        try:
            done = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=40, env=env)
            print(f"Node {label}: {(done.stdout or done.stderr).strip()[:200]}")
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(f"Node {label}: {exc}")


def _heal_wrangler_connection(settings: Settings, first_output: str) -> int:
    """wrangler said 'fetch failed'. Test the token directly, show wrangler's real error from its
    log, then try wrangler with other network settings and keep the first that works."""
    import glob
    import json
    import os
    import re
    import shutil
    import subprocess

    import httpx

    from .doctor import _wrangler
    from .publish import wrangler_env

    token = auth.load_cloudflare_token(settings.data_dir)
    acct = settings.site.publish_account_id
    url = f"https://api.cloudflare.com/client/v4/accounts/{acct}/pages/projects"
    try:
        r = httpx.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=25,
                      verify=not settings.site.publish_skip_tls_check)
        print(f"Direct check of the token (Python): HTTP {r.status_code}"
              + ("  -> token is GOOD" if r.status_code == 200 else f"  {r.text[:160]}"))
    except Exception as exc:  # noqa: BLE001
        print(f"Direct check of the token (Python): could not connect ({str(exc)[:120]})")
    node = shutil.which("node")
    if node:
        js = ("fetch(process.env.U,{headers:{Authorization:'Bearer '+process.env.T}})"
              ".then(r=>console.log('HTTP '+r.status))"
              ".catch(e=>console.log('ERROR '+e.message+' / '+(e.cause&&(e.cause.code||e.cause.message))))")
        env = {**wrangler_env(settings), "U": url, "T": token or ""}
        try:
            done = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=40, env=env)
            print("Direct check of the token (Node):", (done.stdout or done.stderr).strip()[:200])
        except (OSError, subprocess.TimeoutExpired) as exc:
            print("Direct check of the token (Node):", exc)
    logs = sorted(glob.glob(os.path.join(os.environ.get("XDG_CONFIG_HOME") or
                                         os.path.join(os.environ.get("APPDATA", ""), "xdg.config"),
                                         ".wrangler", "logs", "*.log")), key=os.path.getmtime)
    if logs:
        text = open(logs[-1], encoding="utf-8", errors="replace").read()
        lines = [ln.strip() for ln in text.splitlines()
                 if re.search(r"cause|ECONN|ENOTFOUND|ETIMEDOUT|EAI_|CERT|UNABLE|SSL|TLS|proxy", ln, re.I)]
        print("wrangler's own log says:")
        for ln in lines[:8] or ["(nothing more specific)"]:
            print("   ", ln[:200])
    variants = [
        ("without the Windows certificate store", {"NODE_OPTIONS": None}),
        ("with the certificate check off for sure", {"NODE_TLS_REJECT_UNAUTHORIZED": "0", "NODE_OPTIONS": None}),
        ("without any proxy", {"HTTPS_PROXY": None, "https_proxy": None, "HTTP_PROXY": None}),
        ("IPv4 first", {"NODE_OPTIONS": "--dns-result-order=ipv4first"}),
        ("IPv4 first, no certificate store", {"NODE_OPTIONS": "--dns-result-order=ipv4first --no-network-family-autoselection"}),
    ]
    store = settings.data_dir / "wrangler-env.json"
    old = store.read_text(encoding="utf-8") if store.exists() else None
    for label, change in variants:
        store.write_text(json.dumps(change), encoding="utf-8")
        code, out = _wrangler(settings, "pages", "project", "list")
        if code == 0 and settings.site.publish_project in out:
            print(f"WORKS {label}. Saved that setting; uploads will use it.")
            return 0
        print(f"tried wrangler {label}: still failing")
    if old is None:
        store.unlink(missing_ok=True)
    else:
        store.write_text(old, encoding="utf-8")
    print("FAILED: wrangler cannot connect to Cloudflare on this PC under any setting tried.")
    print("Cloudflare said:", " ".join(first_output.split())[-300:])
    _node_connect_diagnosis(settings)
    return 1


def cmd_check_cloudflare(settings: Settings, _: argparse.Namespace) -> int:
    """Try the saved Cloudflare token for real and say plainly whether uploads will work."""
    from .doctor import _wrangler

    if not settings.site.publish_project:
        print("FAILED: site.publish_project is not set in config.yaml.")
        return 1
    if not settings.site.publish_account_id:
        print("FAILED: site.publish_account_id is missing from config.yaml (add it under 'site:').")
        return 1
    if not auth.load_cloudflare_token(settings.data_dir):
        print("FAILED: no Cloudflare token saved yet. Run 'Set Cloudflare token.bat'.")
        return 1
    code, out = _wrangler(settings, "pages", "project", "list")
    if code == 0 and settings.site.publish_project in out:
        print(f"WORKS: Cloudflare accepted the token and found '{settings.site.publish_project}'. "
              "Uploads will work.")
        return 0
    low = out.lower()
    if "fetch failed" in low or "connectivity" in low or "timed out" in low:
        return _heal_wrangler_connection(settings, out)
    if "9109" in low or "invalid" in low:
        why = "Cloudflare rejected the token (mistyped, expired or deleted). Create a new one and paste again."
    elif "10000" in low or "authentication" in low or "permission" in low:
        why = "the token is valid but lacks permission. It needs Account > Cloudflare Pages > Edit."
    elif code == 0:
        why = (f"the token works but project '{settings.site.publish_project}' is not in that account. "
               "Check publish_account_id.")
    else:
        why = "Cloudflare could not be reached or answered unexpectedly."
    print(f"FAILED: {why}")
    print("Cloudflare said:", " ".join(out.split())[-300:])
    return 1


def cmd_set_cloudflare_token(settings: Settings, _: argparse.Namespace) -> int:
    raw = input("Paste the Cloudflare API token here and press Enter: ")
    token = auth.clean_token(raw)
    if not token:
        print("No token entered.", file=sys.stderr)
        return 1
    removed = len(raw.strip()) - len(token)
    print(f"Received {len(token)} characters, starting {token[:4]}... ending ...{token[-4:]}"
          + (f" ({removed} stray character(s) removed)" if removed else "")
          + ". A Cloudflare token is normally about 40.")
    auth.save_cloudflare_token(settings.data_dir, token)
    print("Cloudflare token saved (readable only by this user account). Testing it...")
    return cmd_check_cloudflare(settings, argparse.Namespace())


def cmd_doctor(settings: Settings, _: argparse.Namespace) -> int:
    from .doctor import run_checks

    database = _prepare_database(settings)
    try:
        results = run_checks(settings, database)
    finally:
        database.close()
    failed = 0
    for name, (ok, message) in results:
        failed += not ok
        print(f"{'OK  ' if ok else 'FAIL'} {name}: {message}")
    print("\nEverything looks good." if not failed else f"\n{failed} thing(s) need attention.")
    return 1 if failed else 0


COMMANDS = {
    "doctor": (cmd_doctor, "check this machine is set up correctly (run after moving the app)"),
    "set-cloudflare-token": (cmd_set_cloudflare_token, "save a Cloudflare API token for uploads"),
    "check-cloudflare": (cmd_check_cloudflare, "test the saved Cloudflare token for real"),
    "export": (cmd_export, "write the digest as plain web pages (no server needed to view)"),
    "publish": (cmd_publish, "build the web pages and upload them to Cloudflare Pages"),
    "set-password": (cmd_set_password, "set the password for the private site"),
    "set-api-key": (cmd_set_api_key, "save the OpenAI API key on this machine"),
    "login": (cmd_login, "open a browser to sign in to the publications (do this once)"),
    "check-sources": (cmd_check_sources, "test every publication's feed or listing page"),
    "run": (cmd_run, "run the daily digest now"),
    "serve": (cmd_serve, "run the private site and the daily schedule"),
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pressdigest",
        description="Press Digest: a private daily summary of subscribed trade press.",
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH,
                        help="path to config.yaml (default: ./config.yaml)")
    parser.add_argument("-v", "--verbose", action="store_true", help="more detailed logging")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, (_, help_text) in COMMANDS.items():
        p = sub.add_parser(name, help=help_text)
        if name == "login":
            p.add_argument("sources", nargs="*", help="publication keys (default: all)")
    args = parser.parse_args(argv)

    try:
        settings = load_settings(args.config)
    except (FileNotFoundError, ValueError) as exc:
        print(f"Configuration problem: {exc}", file=sys.stderr)
        return 2
    _setup_logging(settings, args.verbose)
    handler = COMMANDS[args.command][0]
    return handler(settings, args)


if __name__ == "__main__":
    sys.exit(main())
