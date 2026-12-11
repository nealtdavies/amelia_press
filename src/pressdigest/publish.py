"""Builds the static site and uploads it to Cloudflare Pages."""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import subprocess
from dataclasses import dataclass

from . import auth, db
from .config import Settings
from .export import export_site

log = logging.getLogger(__name__)

SITE_DIRNAME = "site"
DEPLOY_TIMEOUT_SECONDS = 600


def wrangler_command() -> list[str] | None:
    """How to run wrangler: the copy bundled with the portable install (PRESSDIGEST_WRANGLER),
    otherwise npx. None if neither is available."""
    bundled = os.environ.get("PRESSDIGEST_WRANGLER")
    if bundled and os.path.exists(bundled):
        return [bundled]
    npx = shutil.which("npx")
    return [npx, "--yes", "wrangler"] if npx else None


def _deploy(settings: Settings, folder, branch: str) -> tuple[bool, str]:
    wrangler = wrangler_command()
    if wrangler is None:
        return False, "wrangler not available"
    command = [*wrangler, "pages", "deploy", str(folder), "--project-name", settings.site.publish_project,
               "--branch", branch, "--commit-dirty=true"]
    try:
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=DEPLOY_TIMEOUT_SECONDS, stdin=subprocess.DEVNULL, check=False,
                              env=wrangler_env(settings), cwd=settings.data_dir)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    return done.returncode == 0, ((done.stdout or "") + (done.stderr or "")).strip()


def publish_public_assets(settings: Settings) -> None:
    """Puts the home-screen icon on the public address (the production branch), because the
    digest itself sits behind the login and iOS cannot fetch the icon from there."""
    from .export import PACKAGE_DIR

    icon = PACKAGE_DIR / "static" / "apple-touch-icon.png"
    marker = settings.data_dir / "public-assets.sha"
    digest = hashlib.sha256(icon.read_bytes()).hexdigest()
    if marker.exists() and marker.read_text().strip() == digest:
        return
    out = settings.data_dir / "public"
    (out / "static").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(icon, out / "static" / "apple-touch-icon.png")
    (out / "index.html").write_text("<!doctype html><title></title>", encoding="utf-8")
    ok, output = _deploy(settings, out, settings.site.production_branch)
    if ok:
        marker.write_text(digest)
        log.info("published the public home-screen icon")
    else:
        log.warning("could not publish the public icon: %s", output[-300:])


@dataclass(frozen=True)
class PublishResult:
    ok: bool
    message: str


def wrangler_env(settings: Settings) -> dict[str, str]:
    """Environment for running wrangler: Cloudflare credentials and the TLS workaround."""
    env = os.environ.copy()
    token = auth.load_cloudflare_token(settings.data_dir)
    if token and not env.get("CLOUDFLARE_API_TOKEN"):
        env["CLOUDFLARE_API_TOKEN"] = token
    if settings.site.publish_account_id:
        env.setdefault("CLOUDFLARE_ACCOUNT_ID", settings.site.publish_account_id)
    if not (env.get("HTTPS_PROXY") or env.get("https_proxy")):
        # Python honours the Windows proxy setting but Node (wrangler) does not: pass it on.
        import urllib.request

        found = urllib.request.getproxies()
        proxy = found.get("https") or found.get("http")
        if proxy:
            env["HTTPS_PROXY"] = proxy
    if settings.site.publish_skip_tls_check:
        # Scoped to wrangler; nothing else in the app is affected.
        env["NPM_CONFIG_STRICT_SSL"] = "false"
        env["NODE_TLS_REJECT_UNAUTHORIZED"] = "0"
    # Overrides found by 'check-cloudflare' when the defaults do not connect on this PC
    # (a null value removes that variable).
    overrides = settings.data_dir / "wrangler-env.json"
    if overrides.exists():
        try:
            import json

            for key, value in json.loads(overrides.read_text(encoding="utf-8")).items():
                if value is None:
                    env.pop(key, None)
                else:
                    env[key] = str(value)
        except (OSError, ValueError):
            log.warning("ignoring unreadable %s", overrides)
    return env


def is_configured(settings: Settings) -> bool:
    return bool(settings.site.publish_project)


def publish(settings: Settings, database: db.Database) -> PublishResult:
    """Export the pages, then upload them. Never raises: the result says what happened."""
    if not is_configured(settings):
        return PublishResult(False, "Publishing is not set up (site.publish_project is empty).")
    wrangler = wrangler_command()
    if wrangler is None:
        return PublishResult(False, "Node.js is not installed (npx was not found).")
    out_dir = settings.data_dir / SITE_DIRNAME
    try:
        pages = export_site(settings, database, out_dir)
    except Exception as exc:  # noqa: BLE001 - reported to the operator
        log.exception("export failed")
        return PublishResult(False, f"Could not build the pages: {exc}")
    command = [*wrangler, "pages", "deploy", str(out_dir),
               "--project-name", settings.site.publish_project,
               "--branch", settings.site.publish_branch,
               "--commit-dirty=true"]
    env = wrangler_env(settings)
    try:
        # Run from the data folder so wrangler never picks up a stray config file from the project.
        done = subprocess.run(command, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=DEPLOY_TIMEOUT_SECONDS,
                              stdin=subprocess.DEVNULL, check=False, env=env, cwd=settings.data_dir)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return PublishResult(False, f"Upload did not finish: {exc}")
    output = (done.stdout + "\n" + done.stderr).strip()
    if done.returncode != 0:
        log.warning("upload failed: %s", output[-1500:])
        hint = " Run 'npx wrangler login' once on this computer." if "login" in output.lower() else ""
        return PublishResult(False, f"Upload failed.{hint} {output[-300:]}")
    log.info("published %s page(s) to Cloudflare Pages", pages)
    try:
        publish_public_assets(settings)
    except Exception:  # noqa: BLE001 - the icon is cosmetic; never fail the publish over it
        log.exception("public icon upload failed")
    return PublishResult(True, f"Published {pages} pages.")
