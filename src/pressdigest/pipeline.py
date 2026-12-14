"""The daily run: discover, read, summarise, and record every story."""

from __future__ import annotations

import logging
import threading
from collections import Counter
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import date, datetime, timedelta, timezone
from typing import Any

from . import db
from .browser import Fetcher
from .config import Settings, SourceConfig
from .discovery import discover
from .extract import classify_page, published_date
from .summarise import Summariser

log = logging.getLogger(__name__)

# Feed items older than this are ignored. Covers a missed day without flooding
# the page on the very first run.
MAX_ITEM_AGE = timedelta(hours=48)

# Stories found on a listing page carry no date. A story whose page says it was published
# this long before the day it was found is old news (for example still on the listing
# after an outage) and is not shown.
OLD_AFTER = timedelta(days=2)
# How far back already-collected stories have their publish date checked, and how many
# per run, so the first run after an update tidies recent days without taking hours.
RECHECK_DAYS = 7
RECHECK_PER_RUN = 150

_run_lock = threading.Lock()


class RunAlreadyInProgress(Exception):
    pass


def today_local(settings: Settings, now: datetime | None = None) -> date:
    now = now or datetime.now(timezone.utc)
    return now.astimezone(settings.schedule.tz).date()


def run_digest(
    settings: Settings,
    database: db.Database,
    open_fetcher: Callable[[], AbstractContextManager[Fetcher]],
    summariser: Summariser,
    *,
    trigger: str = "scheduled",
    digest_date: date | None = None,
) -> dict[str, Any]:
    """Run once. Only one run may be in progress at a time."""
    if not _run_lock.acquire(blocking=False):
        raise RunAlreadyInProgress("a run is already in progress")
    try:
        digest_date = digest_date or today_local(settings)
        run_id = database.start_run(digest_date, trigger)
        log.info("run %s started for %s (%s)", run_id, digest_date, trigger)
        try:
            detail = _run(settings, database, open_fetcher, summariser, digest_date)
        except Exception as exc:
            log.exception("run %s failed", run_id)
            database.finish_run(run_id, "failed", {"error": f"{type(exc).__name__}: {exc}"})
            raise
        status = "completed_with_issues" if detail["issues"] else "completed"
        database.finish_run(run_id, status, detail)
        log.info("run %s %s: %s", run_id, status, detail["counts"])
        return detail
    finally:
        _run_lock.release()


def _run(settings: Settings, database: db.Database,
         open_fetcher: Callable[[], AbstractContextManager[Fetcher]],
         summariser: Summariser, digest_date: date) -> dict[str, Any]:
    issues: list[str] = []
    unreachable: list[str] = []
    summarised_before = {a.id for a in database.articles_for_date(digest_date) if a.summary}
    retried = database.requeue_failed_loads(digest_date)
    if retried:
        log.info("trying %s article(s) again that failed to load earlier", retried)
    with open_fetcher() as fetcher:
        for source in settings.enabled_sources():
            problem = _process_source(source, fetcher, database, summariser, digest_date)
            if problem:
                issues.append(f"{source.name}: {problem}")
                health = database.source_health().get(source.key)
                if health is not None and health["state"] == "error":
                    unreachable.append(source.key)

        tidied_days = _recheck_dates(settings, database, fetcher, digest_date)

    # Earlier days that lost old stories get their top stories chosen again.
    for day in sorted(tidied_days - {digest_date}):
        _build_overview(settings, database, summariser, day)
    _catch_up_summaries(settings, database, summariser, digest_date)
    summarised_after = {a.id for a in database.articles_for_date(digest_date) if a.summary}
    existing = database.overview(digest_date)
    # Nothing new to rank: keep the existing overview rather than pay to rebuild it.
    if summarised_after != summarised_before or not (existing and existing.get("top_stories")):
        _build_overview(settings, database, summariser, digest_date)
    counts = Counter(a.status for a in database.articles_for_date(digest_date))
    sources = len(settings.enabled_sources())
    return {"counts": dict(counts), "issues": issues,
            # Every publication failed to list its stories: most likely the internet or a
            # wider outage, so the scheduler tries the whole run again soon.
            "all_unreachable": sources > 0 and len(unreachable) == sources}


def _recheck_dates(settings: Settings, database: db.Database, fetcher: Fetcher,
                   digest_date: date) -> set[date]:
    """Look up the publish date of recent stories collected before dates were checked, and
    hide the ones that were old news. Each story is checked once. Returns the days that
    lost stories."""
    sources = {s.key: s for s in settings.enabled_sources() if s.mode == "full"}
    health = database.source_health()
    since = digest_date - timedelta(days=RECHECK_DAYS)
    hidden = 0
    tidied: set[date] = set()
    for article in database.undated_to_check(since, RECHECK_PER_RUN):
        source = sources.get(article.source_key)
        state = health[article.source_key]["state"] if article.source_key in health else "ok"
        if source is None or state == "blocked":
            continue  # never press a site that refused access
        try:
            page = fetcher.get_page(article.url)
        except Exception as exc:  # noqa: BLE001 - try again on a later run
            log.info("date check for %s postponed: %s", article.url, exc)
            continue
        published = published_date(page.body, page.url)
        if published is None:
            database.update_article(article.id, date_checked=1)
            continue
        database.update_article(article.id, published_at=published.isoformat(), date_checked=1)
        found_on = date.fromisoformat(article.digest_date)
        if is_old(published, found_on):
            database.update_article(article.id, status=db.OLD,
                                    error=f"published {published.isoformat()}: old news")
            hidden += 1
            tidied.add(found_on)
    if hidden:
        log.info("hid %s story/stories that turned out to be old news", hidden)
    return tidied


def _catch_up_summaries(settings: Settings, database: db.Database, summariser: Summariser,
                        digest_date: date) -> None:
    """Summarise articles that were read but not summarised, for example because the AI
    service was down during an earlier run. The article text is already stored."""
    names = {s.key: s.name for s in settings.sources}
    missing = [a for a in database.articles_for_date(digest_date, with_body=True)
               if a.status in (db.FULL, db.PARTIAL) and a.body_text and not a.summary]
    for article in missing:
        result = summariser.summarise_article(
            publication=names.get(article.source_key, article.source_key),
            title=article.title, text=article.body_text,
            is_preview=article.status == db.PARTIAL)
        if result.summary is None:
            log.warning("summaries still unavailable (%s); will try again on the next run",
                        result.error)
            return  # the AI is still down: stop rather than fail every remaining article
        database.update_article(article.id, summary=result.summary.summary,
                                theme=result.summary.theme,
                                claim_type=result.summary.claim_type, error=None)


def _process_source(source: SourceConfig, fetcher: Fetcher, database: db.Database,
                    summariser: Summariser, digest_date: date) -> str | None:
    """Discover and process one source. Returns a problem description, or None."""
    try:
        candidates = discover(source, fetcher, max_age=MAX_ITEM_AGE)
    except Exception as exc:  # DiscoveryError or any other: one bad source must not stop the others
        message = f"could not list stories ({exc})"
        log.warning("%s: %s", source.key, message)
        database.set_source_health(source.key, "error", message)
        return message

    known = database.known_urls([c.url for c in candidates])
    initial_status = db.HEADLINE if source.mode == "headlines" else db.PENDING
    seen_keys = {db.url_key(u) for u in known}
    for candidate in candidates:
        key = db.url_key(candidate.url)
        if candidate.url in known or key in seen_keys:
            continue
        seen_keys.add(key)
        database.add_article(
            source_key=source.key,
            url=candidate.url,
            title=candidate.title,
            feed_summary=candidate.summary,
            published_at=candidate.published_at.isoformat() if candidate.published_at else None,
            digest_date=digest_date,
            status=initial_status,
        )

    if source.mode == "headlines":
        database.set_source_health(source.key, "ok", None)
        return None

    statuses: Counter[str] = Counter()
    for article in database.pending_articles(digest_date):
        if article.source_key != source.key:
            continue
        status = _process_article(source, article, fetcher, database, summariser)
        statuses[status] += 1
        if status == db.BLOCKED:
            # Stop reading this publication for today rather than retrying.
            _mark_remaining(database, digest_date, source.key, db.BLOCKED,
                            "not attempted: the site refused access earlier in this run")
            break

    if statuses[db.BLOCKED]:
        state, message = "blocked", "the site refused access; stopped for today"
    elif statuses[db.LOGIN_REQUIRED] or _looks_signed_out(source, statuses):
        state, message = "login_required", "sign-in has expired, so some articles could not be read"
    else:
        state, message = "ok", None
    database.set_source_health(source.key, state, message)
    return message


def _looks_signed_out(source: SourceConfig, statuses: Counter[str]) -> bool:
    """A subscription site whose articles mostly come back as previews has lost its sign-in,
    even when no paywall wording was configured to say so."""
    if not source.needs_login:
        return False
    total = sum(n for status, n in statuses.items() if status != db.OLD)
    previews = statuses[db.PARTIAL] + statuses[db.LOGIN_REQUIRED]
    return total >= 3 and previews / total >= 0.6


def is_old(published: date, digest_date: date) -> bool:
    return published < digest_date - OLD_AFTER


def _process_article(source: SourceConfig, article: db.Article, fetcher: Fetcher,
                     database: db.Database, summariser: Summariser) -> str:
    try:
        page = fetcher.get_page(article.url)
    except Exception as exc:
        database.update_article(article.id, status=db.FAILED, error=f"page load failed: {exc}")
        return db.FAILED

    if article.published_at is None:
        # Found without a date (a listing page, or a feed item with none): use the page's own.
        published = published_date(page.body, page.url)
        if published is not None:
            database.update_article(article.id, published_at=published.isoformat(), date_checked=1)
            if is_old(published, date.fromisoformat(article.digest_date)):
                database.update_article(article.id, status=db.OLD,
                                        error=f"published {published.isoformat()}: old news")
                return db.OLD
        else:
            database.update_article(article.id, date_checked=1)

    extraction = classify_page(
        http_status=page.status,
        html=page.body,
        url=page.url,
        min_words=source.min_words,
        paywall_phrases=source.paywall_phrases,
    )
    fields: dict[str, Any] = {"status": extraction.status, "word_count": extraction.word_count,
                              "body_text": extraction.text, "error": extraction.note}

    if extraction.status in (db.FULL, db.PARTIAL) and extraction.text:
        result = summariser.summarise_article(
            publication=source.name,
            title=article.title,
            text=extraction.text,
            is_preview=extraction.status == db.PARTIAL,
        )
        if result.summary:
            fields.update(summary=result.summary.summary, theme=result.summary.theme,
                          claim_type=result.summary.claim_type)
        else:
            fields["error"] = f"summary unavailable: {result.error}"
    database.update_article(article.id, **fields)
    return extraction.status


def _mark_remaining(database: db.Database, digest_date: date, source_key: str,
                    status: str, note: str) -> None:
    for article in database.pending_articles(digest_date):
        if article.source_key == source_key:
            database.update_article(article.id, status=status, error=note)


def _build_overview(settings: Settings, database: db.Database, summariser: Summariser,
                    digest_date: date) -> None:
    names = {s.key: s.name for s in settings.sources}
    items = [
        {"id": a.id, "publication": names.get(a.source_key, a.source_key),
         "title": a.title, "summary": a.summary}
        for a in database.articles_for_date(digest_date)
        if a.summary
    ]
    stories = summariser.overview(items, settings.ai.top_stories)
    database.save_overview(digest_date, {"top_stories": [s.model_dump() for s in stories]})
