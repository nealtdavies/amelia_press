"""Writes the digest as a folder of plain web pages, ready to host anywhere.

The live site needs a running server; this does not. Each day becomes one page per
section (``/day/2026-11-05/top/``), and ``/`` is the latest day. Sign-in is left to
the host (Cloudflare Access), so the pages themselves carry no forms.
"""

from __future__ import annotations

import json
import logging
import shutil
from datetime import date, datetime, timezone
from pathlib import Path

import jinja2

from . import db
from .config import Settings
from .pipeline import today_local
from .web import PACKAGE_DIR, SECURITY_HEADERS, _safe_url, day_context, format_time

log = logging.getLogger(__name__)

MAX_DAYS = 60

# Cloudflare Pages reads this file for response headers. Pages change daily, so
# browsers should re-check rather than reuse an old copy.
_HEADERS = {**SECURITY_HEADERS, "Cache-Control": "no-cache", "X-Robots-Tag": "noindex, nofollow"}


def static_tab_href_for(day: date):  # noqa: ANN201
    return lambda tab: f"/day/{day.isoformat()}/{tab}/"


def static_day_href(day: date, tab: str) -> str:
    return f"/day/{day.isoformat()}/{tab}/"


def public_icon_url(settings: Settings) -> str:
    """The home-screen icon must be fetchable without signing in, so it is served from the
    project's public (production) address, not the protected preview site."""
    project = settings.site.publish_project
    return f"https://{project}.pages.dev/static/apple-touch-icon.png" if project else "/static/apple-touch-icon.png"


def export_site(settings: Settings, database: db.Database, out_dir: Path) -> int:
    """Rebuild ``out_dir`` from scratch. Returns how many pages were written."""
    out_dir = out_dir.resolve()
    # Only ever empty a folder inside the data directory, never an arbitrary path.
    if settings.data_dir.resolve() not in out_dir.parents:
        raise ValueError(f"refusing to write the site outside {settings.data_dir}")
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)

    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(PACKAGE_DIR / "templates")),
        autoescape=True,
    )
    env.filters["safe_url"] = _safe_url
    env.filters["localtime"] = lambda value: format_time(value, settings)
    template = env.get_template("day.html")

    days = database.digest_dates(limit=MAX_DAYS) or [today_local(settings)]
    tabs = ["top", "watchlist", "status", *(s.key for s in settings.enabled_sources())]
    # Changes with every export. Pages carry it, and latest.json holds the newest, so an
    # open page can tell when newer stories have been published.
    version = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    pages = 0
    for day in days:
        for tab in tabs:
            context = day_context(settings, database, day, tab,
                                  tab_href=static_tab_href_for(day),
                                  day_href=static_day_href, static_site=True)
            html = template.render(**context, site_title=settings.site.title,
                                   csrf="", notice=None, can_run=False,
                                   icon_url=public_icon_url(settings), site_version=version)
            target = out_dir / "day" / day.isoformat() / tab / "index.html"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(html, encoding="utf-8")
            if day == days[0] and tab == "top":
                (out_dir / "index.html").write_text(html, encoding="utf-8")
                pages += 1
            pages += 1

    (out_dir / "latest.json").write_text(
        json.dumps({"latest": days[0].isoformat(), "version": version}), encoding="utf-8")
    shutil.copytree(PACKAGE_DIR / "static", out_dir / "static")
    headers = "/*\n" + "".join(f"  {k}: {v}\n" for k, v in _HEADERS.items())
    (out_dir / "_headers").write_text(headers, encoding="utf-8")
    log.info("exported %s page(s) for %s day(s) to %s", pages, len(days), out_dir)
    return pages
