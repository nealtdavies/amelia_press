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
    error           TEXT,
    attempts        INTEGER NOT NULL DEFAULT 0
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

UNREAD_STATUSES = (LOGIN_REQUIRED, BLOCKED, FAILED)

# A page that failed to load (site down, timeout) is tried this many times in
# total. Sign-in walls and refusals are never retried automatically.
MAX_ATTEMPTS = 3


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
    attempts: int = 0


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
        """Bring databases created by earlier versions up to the current schema."""
        with self._tx() as conn:
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(articles)")}
            if "attempts" not in columns:
                conn.execute("ALTER TABLE articles ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")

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
        if not urls:
            return set()
        with self._lock:
            placeholders = ",".join("?" * len(urls))
            rows = self._conn.execute(
                # Only "?" placeholders are interpolated; values are bound parameters.
                f"SELECT url FROM articles WHERE url IN ({placeholders})", urls  # noqa: S608
            ).fetchall()
        return {row["url"] for row in rows}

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
                   "claim_type", "error", "title", "attempts"}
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
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM articles WHERE digest_date = ? ORDER BY source_key, id",
                (digest_date.isoformat(),),
            ).fetchall()
        return [_row_to_article(row, with_body) for row in rows]

    def pending_articles(self, digest_date: date) -> list[Article]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM articles WHERE digest_date = ? AND status = ? ORDER BY id",
                (digest_date.isoformat(), PENDING),
            ).fetchall()
        return [_row_to_article(row, False) for row in rows]

    def digest_dates(self, limit: int = 60) -> list[date]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT digest_date FROM articles ORDER BY digest_date DESC LIMIT ?",
                (limit,),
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

    def requeue_failed(self, digest_date: date) -> int:
        """Put the day's failed page loads back in the queue, up to MAX_ATTEMPTS."""
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE articles SET status = ? WHERE digest_date = ? AND status = ? "
                "AND attempts < ?",
                (PENDING, digest_date.isoformat(), FAILED, MAX_ATTEMPTS),
            )
            return cur.rowcount

    def articles_missing_summary(self, digest_date: date) -> list[Article]:
        """Articles whose text was read but the AI could not summarise (e.g. an outage)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM articles WHERE digest_date = ? AND status IN (?, ?) "
                "AND body_text IS NOT NULL AND summary IS NULL ORDER BY id",
                (digest_date.isoformat(), FULL, PARTIAL),
            ).fetchall()
        return [_row_to_article(row, True) for row in rows]

    def outstanding_work(self, digest_date: date) -> dict[str, int]:
        """What a later retry could still fix for the day. All zero means nothing to do."""
        day = digest_date.isoformat()
        with self._lock:
            missing = self._conn.execute(
                "SELECT COUNT(*) FROM articles WHERE digest_date = ? AND status IN (?, ?) "
                "AND body_text IS NOT NULL AND summary IS NULL",
                (day, FULL, PARTIAL),
            ).fetchone()[0]
            failed = self._conn.execute(
                "SELECT COUNT(*) FROM articles WHERE digest_date = ? AND status = ? "
                "AND attempts < ?",
                (day, FAILED, MAX_ATTEMPTS),
            ).fetchone()[0]
            summarised = self._conn.execute(
                "SELECT COUNT(*) FROM articles WHERE digest_date = ? AND summary IS NOT NULL",
                (day,),
            ).fetchone()[0]
            has_overview = self._conn.execute(
                "SELECT 1 FROM overviews WHERE digest_date = ?", (day,)
            ).fetchone() is not None
        return {
            "missing_summaries": missing,
            "failed_pages": failed,
            "missing_overview": int(summarised > 0 and not has_overview),
        }

    def has_completed_run(self, digest_date: date) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM runs WHERE digest_date = ? AND trigger = 'scheduled' "
                "AND status IN ('completed', 'completed_with_issues') LIMIT 1",
                (digest_date.isoformat(),),
            ).fetchone()
        return row is not None

    def last_completed_at(self) -> str | None:
        """Finish time of the newest run that produced content, or None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT finished_at FROM runs "
                "WHERE status IN ('completed', 'completed_with_issues') "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return row["finished_at"] if row else None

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
        attempts=row["attempts"],
    )
