"""Command-line entry point: ``pressdigest <command>``."""

from __future__ import annotations

import argparse
import getpass
import logging
import os
import sys
import threading
from datetime import timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import auth, browser, db
from .config import DEFAULT_CONFIG_PATH, Settings, load_settings
from .discovery import DiscoveryError, advertised_feed, find_feed_links, parse_feed
from .pipeline import RunAlreadyInProgress, run_digest

log = logging.getLogger("pressdigest")

API_KEY_FILE = "anthropic-api-key.txt"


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
    for noisy in ("httpx", "httpcore", "anthropic", "trafilatura"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _ensure_api_key(settings: Settings) -> None:
    """Use ANTHROPIC_API_KEY from the environment, or the key saved with set-api-key."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return
    path = settings.data_dir / API_KEY_FILE
    if path.exists():
        os.environ["ANTHROPIC_API_KEY"] = path.read_text(encoding="utf-8").strip()
        return
    raise SystemExit("No Anthropic API key. Run 'pressdigest set-api-key' or set ANTHROPIC_API_KEY.")


def _summariser(settings: Settings):  # noqa: ANN202 - import kept local to speed up other commands
    from .summarise import ClaudeSummariser

    _ensure_api_key(settings)
    return ClaudeSummariser(settings.ai)


def _open_fetcher(settings: Settings):  # noqa: ANN202
    return lambda: browser.fetcher(settings.profile_dir, settings.browser)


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
    key = getpass.getpass("Anthropic API key: ").strip()
    if not key:
        print("No key entered.", file=sys.stderr)
        return 1
    auth._write_private(settings.data_dir / API_KEY_FILE, key)  # noqa: SLF001 - same package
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
    browser.interactive_login(settings.profile_dir, settings.browser, urls)
    print("Browser closed. Sign-ins are saved in", settings.profile_dir)
    return 0


def cmd_check_sources(settings: Settings, _: argparse.Namespace) -> int:
    """Check each publication's feed or listing page, and suggest feeds the site advertises."""
    failures = 0
    with browser.fetcher(settings.profile_dir, settings.browser) as fetch:
        for source in settings.sources:
            label = f"{source.name} [{source.key}]" + ("" if source.enabled else " (disabled)")
            try:
                if source.discovery in ("auto", "feed"):
                    feed_url = (source.feed_url if source.discovery == "feed"
                                else advertised_feed(source, fetch))
                    print(f"      {source.name}: using feed {feed_url}")
                    page = fetch.get_raw(feed_url)
                    if page.status is None or page.status >= 400:
                        raise DiscoveryError(f"HTTP {page.status}")
                    items = parse_feed(page.body, source, max_age=timedelta(days=3650))
                    print(f"OK    {label}: feed has {len(items)} usable item(s)")
                    if items:
                        print(f"      newest: {items[0].title}")
                else:
                    from .discovery import discover

                    items = discover(source, fetch, max_age=timedelta(days=3650))
                    print(f"OK    {label}: listing page gave {len(items)} article link(s)")
            except Exception as exc:  # report and carry on with the next source
                failures += 1
                print(f"FAIL  {label}: {exc}")
                try:
                    home = fetch.get_page(source.homepage)
                    feeds = find_feed_links(home.body, home.url)
                    if feeds:
                        print("      the site advertises these feeds:")
                        for url in feeds:
                            print(f"        {url}")
                except Exception as home_exc:
                    print(f"      could not open homepage either: {home_exc}")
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


def cmd_serve(settings: Settings, _: argparse.Namespace) -> int:
    import uvicorn

    from .scheduler import DailyScheduler
    from .web import create_app

    if auth.load_password_hash(settings.data_dir) is None:
        raise SystemExit("Set a site password first: pressdigest set-password")
    summariser = _summariser(settings)
    database = _prepare_database(settings)
    open_fetcher = _open_fetcher(settings)

    def scheduled_run() -> None:
        run_digest(settings, database, open_fetcher, summariser, trigger="scheduled")

    def manual_run() -> None:
        def _target() -> None:
            try:
                run_digest(settings, database, open_fetcher, summariser, trigger="manual")
            except RunAlreadyInProgress:
                log.info("manual run skipped: a run is already in progress")
            except Exception:
                log.exception("manual run failed")

        threading.Thread(target=_target, name="manual-run", daemon=True).start()

    scheduler = DailyScheduler(settings, database, scheduled_run)
    scheduler.start()
    app = create_app(settings, database, trigger_run=manual_run)
    try:
        uvicorn.run(app, host=settings.site.host, port=settings.site.port,
                    proxy_headers=True, forwarded_allow_ips="127.0.0.1", log_level="info")
    finally:
        scheduler.stop()
        database.close()
    return 0


COMMANDS = {
    "set-password": (cmd_set_password, "set the password for the private site"),
    "set-api-key": (cmd_set_api_key, "save the Anthropic API key on this machine"),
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
