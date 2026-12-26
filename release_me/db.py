"""The database every store shares: documents kept by collection and key.

A document is one record as text (``body``) with the few values it is looked up by kept beside it (``fields``). The
stores ask for nothing else, so the same code runs on a SQLite file (one computer, and the tests) and on Google's
Firestore (``firestore_db.py``), for a website that sleeps and keeps nothing on its own disk.

Changes that depend on what is there are made in a transaction, which follows Firestore's rules on both, so that the
tests on SQLite catch what Firestore would refuse:

* everything is read before anything is written;
* the work may be run more than once, so it changes nothing outside the database.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TypeVar

from .config import Settings

Value = str | int | bool
Result = TypeVar("Result")
MAX_KEY_BYTES = 1500  # Firestore's limit on a document's name


class Exists(Exception):
    """A document that was to be created is already there."""


def key_of(*parts: str) -> str:
    """A key made from text that may hold anything, such as a sign-in provider's id for someone."""
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def valid_key(key: str) -> bool:
    """Whether Firestore accepts ``key`` as a document's name. A key typed into a web address may not be one."""
    reserved = key in (".", "..") or (key.startswith("__") and key.endswith("__"))
    return bool(key) and "/" not in key and not reserved and len(key.encode()) <= MAX_KEY_BYTES


class Transaction(ABC):
    """Reads and writes that happen together, or not at all."""

    @abstractmethod
    def get(self, collection: str, key: str) -> str | None: ...

    @abstractmethod
    def create(self, collection: str, key: str, body: str, **fields: Value) -> None:
        """As ``put``, but the whole transaction fails with ``Exists`` when the document is already there."""

    @abstractmethod
    def put(self, collection: str, key: str, body: str, **fields: Value) -> None:
        """Save the document, replacing one with the same key."""

    @abstractmethod
    def delete(self, collection: str, key: str) -> None: ...


class Database(ABC):
    @abstractmethod
    def get(self, collection: str, key: str) -> str | None:
        """The body of one document, or ``None``. A key no document could have is simply not found."""

    @abstractmethod
    def find(self, collection: str, **fields: Value) -> list[str]:
        """The bodies of the documents whose fields all have these values, in no particular order."""

    @abstractmethod
    def older(self, collection: str, field: str, than: str) -> list[str]:
        """The bodies of the documents whose ``field`` is text sorting before ``than``."""

    @abstractmethod
    def transaction(self, work: Callable[[Transaction], Result]) -> Result: ...

    # ---- one change on its own
    def put(self, collection: str, key: str, body: str, **fields: Value) -> None:
        self.transaction(lambda t: t.put(collection, key, body, **fields))

    def delete(self, collection: str, key: str) -> None:
        self.transaction(lambda t: t.delete(collection, key))


def open_database(settings: Settings) -> Database:
    """Firestore when a project is named, else a SQLite file in the data folder."""
    if settings.firestore_project:
        from .firestore_db import FirestoreDatabase  # its library is only installed where it is used

        return FirestoreDatabase(settings.firestore_project, settings.firestore_database)
    return SqliteDatabase(settings.data_dir)


class _SqliteTransaction(Transaction):
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._written = False

    def get(self, collection: str, key: str) -> str | None:
        if self._written:
            raise RuntimeError("A transaction reads everything before it writes (as Firestore requires)")
        return _get(self._conn, collection, key)

    def create(self, collection: str, key: str, body: str, **fields: Value) -> None:
        try:
            self._write("INSERT", collection, key, body, fields)
        except sqlite3.IntegrityError:
            raise Exists(f"{collection}/{key}") from None

    def put(self, collection: str, key: str, body: str, **fields: Value) -> None:
        self._write("INSERT OR REPLACE", collection, key, body, fields)

    def _write(self, verb: str, collection: str, key: str, body: str, fields: dict[str, Value]) -> None:
        if not valid_key(key):
            raise ValueError(f"Not a document key: {key!r}")
        self._written = True
        self._conn.execute(f"{verb} INTO documents VALUES (?, ?, ?, ?)",  # noqa: S608 - the verb is ours
                           (collection, key, body, json.dumps(fields)))

    def delete(self, collection: str, key: str) -> None:
        self._written = True
        self._conn.execute("DELETE FROM documents WHERE collection = ? AND key = ?", (collection, key))


def _get(conn: sqlite3.Connection, collection: str, key: str) -> str | None:
    row = conn.execute("SELECT body FROM documents WHERE collection = ? AND key = ?", (collection, key)).fetchone()
    return str(row[0]) if row else None


class SqliteDatabase(Database):
    def __init__(self, data_dir: Path) -> None:
        data_dir.mkdir(parents=True, exist_ok=True)
        self._path = data_dir / "release_me.sqlite3"
        self._lock = threading.Lock()
        with self._open() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS documents (collection TEXT NOT NULL, key TEXT NOT NULL, "
                         "body TEXT NOT NULL, fields TEXT NOT NULL, PRIMARY KEY (collection, key))")

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self._path)
        try:
            with conn:  # saved on the way out, or rolled back if anything failed
                yield conn
        finally:
            conn.close()

    def get(self, collection: str, key: str) -> str | None:
        with self._open() as conn:
            return _get(conn, collection, key)

    def _select(self, collection: str, tests: list[str], values: list[Value]) -> list[str]:
        where = " AND ".join(["collection = ?", *tests])
        with self._open() as conn:
            rows = conn.execute(f"SELECT body FROM documents WHERE {where}",  # noqa: S608 - the tests are ours
                                [collection, *values]).fetchall()
        return [str(row[0]) for row in rows]

    def find(self, collection: str, **fields: Value) -> list[str]:
        values: list[Value] = []
        for name, value in fields.items():
            values += [f"$.{name}", value]
        return self._select(collection, ["json_extract(fields, ?) = ?"] * len(fields), values)

    def older(self, collection: str, field: str, than: str) -> list[str]:
        return self._select(collection, ["json_extract(fields, ?) < ?"], [f"$.{field}", than])

    def transaction(self, work: Callable[[Transaction], Result]) -> Result:
        """One writer at a time."""
        with self._lock, self._open() as conn:
            conn.execute("BEGIN IMMEDIATE")
            return work(_SqliteTransaction(conn))
