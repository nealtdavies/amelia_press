"""The SQLite file every store shares.

One place opens connections, so each store only holds its own tables. The interface is narrow on purpose: it can be
swapped for PostgreSQL without touching callers.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class Database:
    def __init__(self, data_dir: Path) -> None:
        data_dir.mkdir(parents=True, exist_ok=True)
        self._path = data_dir / "release_me.sqlite3"
        self._lock = threading.Lock()

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self._path)
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """One writer at a time. Everything inside is saved together, or not at all if anything fails."""
        with self._lock:
            conn = sqlite3.connect(self._path)
            try:
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    yield conn
            finally:
                conn.close()
