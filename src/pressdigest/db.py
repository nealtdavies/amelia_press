"""SQLite storage. One file, created on first use.

Every discovered article is recorded with an explicit status, so the site can
show exactly what was found, what was read in full, and what could not be read.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
    id              INTEGER PRIMARY KEY,
    source_key      TEXT NOT NULL,
    url             TEXT NOT NULL UNIQUE,
    title           TEXT NOT NULL,
    feed_summary    TEXT,
    published_at    TEXT,
    discovered_at   TEXT NOT NULL,
    digest_date     TEXT NOT NULL,
    status          TEXT NOT NULL,
    word_count      INTEGER,
    body_text       TEXT,
    summary         TEXT,
    theme           TEXT,
    claim_type      TEXT,
    error           TEXT
);
CREATE INDEX IF NOT EXISTS idx_articles_date ON articles (digest_date, source_key);

CREATE TABLE IF NOT EXISTS runs (
    id           INTEGER PRIMARY KEY,
    digest_date  TEXT NOT NULL,
    trigger      TEXT NOT NULL,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    status       TEXT NOT NULL,
    detail       TEXT
);

CREATE TABLE IF NOT EXISTS overviews (
    digest_date  TEXT PRIMARY KEY,
    created_at   TEXT NOT NULL,
    payload      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_health (
    source_key   TEXT PRIMARY KEY,
    checked_at   TEXT NOT NULL,
    state        TEXT NOT NULL,
    message      TEXT
);

CREATE TABLE IF NOT EXISTS watch_terms (
    id          INTEGER PRIMARY KEY,
    term        TEXT NOT NULL UNIQUE COLLATE NOCASE,
    created_at  TEXT NOT NULL
);
"""

# Article statuses.
FULL = "full"                      # full article text read
PARTIAL = "partial"                # page loaded but only a preview was available
LOGIN_REQUIRED = "login_required"  # sign-in wall shown: session has expired
BLOCKED = "blocked"                # site refused or challenged automated access
FAILED = "failed"                  # page or extraction error
HEADLINE = "headline"              # headline-only source (e.g. FT)
PENDING = "pending"                # discovered, not yet processed
OLD = "old"                        # published days before it was found: not shown

UNREAD_STATUSES = (LOGIN_REQUIRED, BLOCKED, FAILED)


_TRACKING = ("utm_", "fbclid", "gclid", "mc_", "cmp", "ref", "source", "ito")


def url_key(url: str) -> str:
    """A link reduced to what identifies the article, for spotting repeats."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower().removeprefix("www.")
    query = sorted((k, v) for k, v in parse_qsl(parts.query)
                   if not k.lower().startswith(_TRACKING))
    path = parts.path.rstrip("/")
    return f"{host}{path}?{urlencode(query)}" if query else f"{host}{path}"


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class Article:
    id: int
    source_key: str
    url: str
    title: str
    feed_summary: str | None
    published_at: str | None
    digest_date: str
    status: str
    word_count: int | None
    summary: str | None
    theme: str | None
    claim_type: str | None
    error: str | None
    body_text: str | None = None


class Database:
    """Thin, thread-safe wrapper around one SQLite connection."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """Bring a database made by an earlier version up to date."""
        with self._lock:
            columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(articles)")}
            if "date_checked" not in columns:
                # 1 once the article's own publish date has been looked for.
                self._conn.execute(
                    "ALTER TABLE articles ADD COLUMN date_checked INTEGER NOT NULL DEFAULT 0")
                self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise

    # Articles -----------------------------------------------------------------

    def known_urls(self, urls: list[str]) -> set[str]:
        """Which of these URLs were already collected on any earlier day (or earlier today).

        Matching ignores tracking parameters, http/https, "www." and trailing slashes,
        so the same article under a slightly different link is not shown twice.
        """
        if not urls:
            return set()
        with self._lock:
            rows = self._conn.execute("SELECT url FROM articles").fetchall()
        stored = {url_key(row["url"]) for row in rows}
        return {u for u in urls if url_key(u) in stored}

    def add_article(
        self,
        *,
        source_key: str,
        url: str,
        title: str,
        feed_summary: str | None,
        published_at: str | None,
        digest_date: date,
        status: str = PENDING,
    ) -> int | None:
        """Insert a newly discovered article. Returns None if the URL is already known."""
        with self._tx() as conn:
            cur = conn.execute(
                """INSERT OR IGNORE INTO articles
                   (source_key, url, title, feed_summary, published_at,
                    discovered_at, digest_date, status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (source_key, url, title, feed_summary, published_at,
                 utcnow(), digest_date.isoformat(), status),
            )
            return cur.lastrowid if cur.rowcount else None

    def update_article(self, article_id: int, **fields: Any) -> None:
        allowed = {"status", "word_count", "body_text", "summary", "theme",
                   "claim_type", "error", "title", "published_at", "date_checked"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"cannot update fields: {sorted(unknown)}")
        if not fields:
            return
        assignments = ", ".join(f"{name} = ?" for name in fields)
        with self._tx() as conn:
            conn.execute(
                # Column names come from the fixed allow-list above; values are bound.
                f"UPDATE articles SET {assignments} WHERE id = ?",  # noqa: S608
                (*fields.values(), article_id),
            )

    def articles_for_date(self, digest_date: date, *, with_body: bool = False) -> list[Article]:
        """The day's stories. Old stories found late (status OLD) are never shown."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM articles WHERE digest_date = ? AND status != ? "
                "ORDER BY source_key, id",
                (digest_date.isoformat(), OLD),
            ).fetchall()
        return [_row_to_article(row, with_body) for row in rows]

    def undated_to_check(self, since: date, limit: int) -> list[Article]:
        """Stories from ``since`` onwards whose publish date has not been looked for yet.
        Headline-only stories are never opened, and sites that refused access are not
        asked again."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM articles WHERE digest_date >= ? AND published_at IS NULL "
                "AND date_checked = 0 AND status NOT IN (?, ?, ?, ?) "
                "ORDER BY digest_date DESC, id LIMIT ?",
                (since.isoformat(), OLD, HEADLINE, BLOCKED, PENDING, limit),
            ).fetchall()
        return [_row_to_article(row, False) for row in rows]

    def pending_articles(self, digest_date: date) -> list[Article]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM articles WHERE digest_date = ? AND status = ? ORDER BY id",
                (digest_date.isoformat(), PENDING),
            ).fetchall()
        return [_row_to_article(row, False) for row in rows]

    def requeue_failed_loads(self, digest_date: date) -> int:
        """Today's articles whose page did not load (a network or site outage) are tried
        again on the next run. Pages that loaded but could not be read are left alone."""
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE articles SET status = ?, error = NULL "
                "WHERE digest_date = ? AND status = ? AND error LIKE 'page load failed%'",
                (PENDING, digest_date.isoformat(), FAILED),
            )
            return cur.rowcount

    def digest_dates(self, limit: int = 60) -> list[date]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT digest_date FROM articles WHERE status != ? "
                "ORDER BY digest_date DESC LIMIT ?",
                (OLD, limit),
            ).fetchall()
        return [date.fromisoformat(row["digest_date"]) for row in rows]

    # Runs ---------------------------------------------------------------------

    def start_run(self, digest_date: date, trigger: str) -> int:
        with self._tx() as conn:
            cur = conn.execute(
                "INSERT INTO runs (digest_date, trigger, started_at, status) VALUES (?, ?, ?, ?)",
                (digest_date.isoformat(), trigger, utcnow(), "running"),
            )
            return int(cur.lastrowid)

    def finish_run(self, run_id: int, status: str, detail: dict[str, Any] | None = None) -> None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE runs SET finished_at = ?, status = ?, detail = ? WHERE id = ?",
                (utcnow(), status, json.dumps(detail or {}), run_id),
            )

    def mark_interrupted_runs(self) -> int:
        """Close runs left 'running' by a crash or shutdown."""
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE runs SET status = 'interrupted', finished_at = ? WHERE status = 'running'",
                (utcnow(),),
            )
            return cur.rowcount

    def fail_stale_pending(self) -> int:
        """Articles left 'pending' by an interrupted run on an earlier day are closed off."""
        today = datetime.now(timezone.utc).date().isoformat()
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE articles SET status = ?, error = ? WHERE status = ? AND digest_date < ?",
                (FAILED, "not processed: an earlier run was interrupted", PENDING, today),
            )
            return cur.rowcount

    def has_completed_run(self, digest_date: date) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM runs WHERE digest_date = ? AND trigger = 'scheduled' "
                "AND status IN ('completed', 'completed_with_issues') LIMIT 1",
                (digest_date.isoformat(),),
            ).fetchone()
        return row is not None

    def last_completed_at(self, digest_date: date) -> datetime | None:
        """When the most recent finished run (any trigger) for this day ended, or None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT MAX(finished_at) AS t FROM runs WHERE digest_date = ? "
                "AND status IN ('completed', 'completed_with_issues')",
                (digest_date.isoformat(),),
            ).fetchone()
        if row is None or row["t"] is None:
            return None
        parsed = datetime.fromisoformat(row["t"])
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)

    def last_run(self) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(
                "SELECT * FROM runs ORDER BY id DESC LIMIT 1"
            ).fetchone()

    # Overviews ----------------------------------------------------------------

    def save_overview(self, digest_date: date, payload: dict[str, Any]) -> None:
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO overviews (digest_date, created_at, payload) VALUES (?, ?, ?)
                   ON CONFLICT(digest_date) DO UPDATE SET
                   created_at = excluded.created_at, payload = excluded.payload""",
                (digest_date.isoformat(), utcnow(), json.dumps(payload)),
            )

    def overview(self, digest_date: date) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload FROM overviews WHERE digest_date = ?",
                (digest_date.isoformat(),),
            ).fetchone()
        return json.loads(row["payload"]) if row else None

    # Source health ------------------------------------------------------------

    def set_source_health(self, source_key: str, state: str, message: str | None = None) -> None:
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO source_health (source_key, checked_at, state, message)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(source_key) DO UPDATE SET
                   checked_at = excluded.checked_at, state = excluded.state,
                   message = excluded.message""",
                (source_key, utcnow(), state, message),
            )

    def source_health(self) -> dict[str, sqlite3.Row]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM source_health").fetchall()
        return {row["source_key"]: row for row in rows}

    # Watch terms --------------------------------------------------------------

    def watch_terms(self) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(
                "SELECT id, term, created_at FROM watch_terms ORDER BY term COLLATE NOCASE"
            ).fetchall()

    def add_watch_term(self, term: str) -> bool:
        with self._tx() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO watch_terms (term, created_at) VALUES (?, ?)",
                (term, utcnow()),
            )
            return cur.rowcount == 1

    def delete_watch_term(self, term_id: int) -> None:
        with self._tx() as conn:
            conn.execute("DELETE FROM watch_terms WHERE id = ?", (term_id,))


def _row_to_article(row: sqlite3.Row, with_body: bool) -> Article:
    return Article(
        id=row["id"],
        source_key=row["source_key"],
        url=row["url"],
        title=row["title"],
        feed_summary=row["feed_summary"],
        published_at=row["published_at"],
        digest_date=row["digest_date"],
        status=row["status"],
        word_count=row["word_count"],
        summary=row["summary"],
        theme=row["theme"],
        claim_type=row["claim_type"],
        error=row["error"],
        body_text=row["body_text"] if with_body else None,
    )
