"""The rules both databases keep. The Firestore half runs when an emulator is running:

    FIRESTORE_EMULATOR_HOST=127.0.0.1:8089 pytest tests/test_database.py
"""

from __future__ import annotations

import os
import threading
import uuid
from pathlib import Path

import pytest

from release_me.db import Database, Exists, SqliteDatabase, Transaction, key_of, valid_key

EMULATOR = os.environ.get("FIRESTORE_EMULATOR_HOST", "")


@pytest.fixture(params=["sqlite", "firestore"])
def db(request: pytest.FixtureRequest, tmp_path: Path) -> Database:
    if request.param == "sqlite":
        return SqliteDatabase(tmp_path)
    if not EMULATOR:
        pytest.skip("no Firestore emulator is running")
    from release_me.firestore_db import FirestoreDatabase

    return FirestoreDatabase(f"test-{uuid.uuid4().hex[:20]}", "(default)")  # its own empty database each time


def test_a_document_is_saved_replaced_and_removed(db: Database) -> None:
    assert db.get("things", "a") is None
    db.put("things", "a", "first", colour="red")
    assert db.get("things", "a") == "first" and db.find("things", colour="red") == ["first"]
    db.put("things", "a", "second", colour="blue")
    assert db.get("things", "a") == "second"
    assert db.find("things", colour="red") == [] and db.find("things", colour="blue") == ["second"]
    db.delete("things", "a")
    db.delete("things", "a")  # removing what is not there is not an error
    assert db.get("things", "a") is None and db.find("things", colour="blue") == []


def test_documents_are_found_by_all_the_values_asked_for(db: Database) -> None:
    db.put("things", "a", "a", owner="x", done=False, size=2)
    db.put("things", "b", "b", owner="x", done=True, size=2)
    db.put("things", "c", "c", owner="y", done=False, size=3)
    db.put("others", "a", "other", owner="x", done=False)
    assert sorted(db.find("things", owner="x")) == ["a", "b"]
    assert db.find("things", owner="x", done=False) == ["a"]
    assert db.find("things", done=True) == ["b"]
    assert db.find("things", size=3) == ["c"]
    assert db.find("things", owner="nobody") == []


def test_older_finds_only_what_sorts_before(db: Database) -> None:
    db.put("things", "a", "a", when="2026-01-01T00:00:00+00:00")
    db.put("things", "b", "b", when="2026-06-01T00:00:00+00:00")
    db.put("things", "c", "c")  # without the field it is never older
    assert db.older("things", "when", "2026-03-01T00:00:00+00:00") == ["a"]


def test_create_refuses_what_is_already_there_and_saves_nothing_else(db: Database) -> None:
    db.put("names", "taken", "first")

    def work(t: Transaction) -> None:
        t.put("things", "beside", "written together")
        t.create("names", "taken", "second")

    with pytest.raises(Exists):
        db.transaction(work)
    assert db.get("names", "taken") == "first" and db.get("things", "beside") is None


def test_a_transaction_that_fails_saves_nothing(db: Database) -> None:
    def work(t: Transaction) -> None:
        t.put("things", "a", "half")
        raise ValueError("stopped")

    with pytest.raises(ValueError, match="stopped"):
        db.transaction(work)
    assert db.get("things", "a") is None


def test_a_transaction_reads_before_it_writes(db: Database) -> None:
    def work(t: Transaction) -> None:
        t.put("things", "a", "written")
        t.get("things", "b")

    with pytest.raises(Exception, match="(?i)read"):
        db.transaction(work)


def test_changes_made_at_once_do_not_overwrite_each_other(db: Database) -> None:
    db.put("counts", "a", "0")

    def add_one() -> None:
        def work(t: Transaction) -> None:
            t.put("counts", "a", str(int(t.get("counts", "a") or "0") + 1))

        db.transaction(work)

    together = [threading.Thread(target=add_one) for _ in range(8)]
    for thread in together:
        thread.start()
    for thread in together:
        thread.join()
    assert db.get("counts", "a") == "8"


@pytest.mark.skipif(not EMULATOR, reason="no Firestore emulator is running")
def test_two_copies_of_the_website_do_not_overwrite_each_other() -> None:
    """While Cloud Run replaces the website, two copies can change the same record."""
    from release_me.firestore_db import FirestoreDatabase

    project = f"test-{uuid.uuid4().hex[:20]}"
    copies = [FirestoreDatabase(project, "(default)") for _ in range(2)]
    copies[0].put("counts", "a", "0")
    failures: list[Exception] = []

    def add(database: Database) -> None:
        def work(t: Transaction) -> None:
            t.put("counts", "a", str(int(t.get("counts", "a") or "0") + 1))

        try:
            for _ in range(4):
                database.transaction(work)
        except Exception as exc:  # noqa: BLE001 - reported below, in the test's own thread
            failures.append(exc)

    together = [threading.Thread(target=add, args=(copy,)) for copy in copies]
    for thread in together:
        thread.start()
    for thread in together:
        thread.join()
    assert failures == [] and copies[1].get("counts", "a") == "8"


@pytest.mark.parametrize("key", ["", ".", "..", "a/b", "__reserved__", "x" * 1501])
def test_a_key_no_document_can_have_is_simply_not_found(db: Database, key: str) -> None:
    assert not valid_key(key)
    assert db.get("things", key) is None
    with pytest.raises(ValueError):
        db.put("things", key, "body")


def test_a_made_key_hides_what_went_into_it() -> None:
    key = key_of("google", "someone/with a slash")
    assert valid_key(key) and "someone" not in key and key != key_of("google", "someone", "with a slash")


# ---------------------------------------------------------------- clashing changes on Firestore, without a Firestore

def _turned_away(monkeypatch: pytest.MonkeyPatch, *failures: Exception):
    """A FirestoreDatabase whose attempts fail with ``failures`` in turn, then succeed."""
    firestore_db = pytest.importorskip("release_me.firestore_db")
    waiting, pauses = list(failures), []

    def attempt(self, run) -> str:
        if waiting:
            raise waiting.pop(0)
        return "done"

    monkeypatch.setattr(firestore_db.FirestoreDatabase, "_run", attempt)
    monkeypatch.setattr(firestore_db.time, "sleep", pauses.append)
    monkeypatch.setattr(firestore_db.random, "uniform", lambda low, high: high)
    database = object.__new__(firestore_db.FirestoreDatabase)  # no client: nothing here reaches Firestore
    database._one_at_a_time = threading.Lock()
    return database, pauses, waiting


def _exhausted() -> ValueError:
    from google.api_core.exceptions import Aborted

    error = ValueError("Failed to commit transaction in 3 attempts.")
    error.__cause__ = Aborted("too much contention")
    return error


def test_a_clash_is_tried_again_after_growing_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    aborted = pytest.importorskip("google.api_core.exceptions").Aborted
    database, pauses, _ = _turned_away(monkeypatch, aborted("read turned away"), _exhausted(), aborted("again"))
    assert database.transaction(lambda t: "unused") == "done" and pauses == [0.2, 0.4, 0.8]


def test_clashes_that_never_stop_are_given_up_on(monkeypatch: pytest.MonkeyPatch) -> None:
    firestore_db = pytest.importorskip("release_me.firestore_db")
    database, pauses, waiting = _turned_away(monkeypatch, *[_exhausted() for _ in range(firestore_db.ROUNDS)])
    with pytest.raises(ValueError, match="Failed to commit"):
        database.transaction(lambda t: "unused")
    assert len(pauses) == firestore_db.ROUNDS - 1 and not waiting


def test_any_other_fault_is_not_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    database, pauses, waiting = _turned_away(monkeypatch, ValueError("a real fault"), ValueError("unreached"))
    with pytest.raises(ValueError, match="a real fault"):
        database.transaction(lambda t: "unused")
    assert pauses == [] and len(waiting) == 1
