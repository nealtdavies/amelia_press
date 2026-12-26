"""The database on Google's Firestore, used when the website runs where it keeps nothing on its own disk.

Facts this module relies on, from Google's own publications and library (read 26 December 2026):

* A transaction's reads come before its writes, and its work may be run again when someone else changed what it read
  (https://docs.cloud.google.com/firestore/docs/manage-data/transactions).
* ``create`` in a transaction fails the commit with ``AlreadyExists`` when the document is there
  (``google/cloud/firestore_v1/base_batch.py`` in google-cloud-firestore).
* Each field is indexed on its own, and several equality tests are answered by merging those indexes, so no index has
  to be built by hand (https://docs.cloud.google.com/firestore/docs/concepts/index-overview).
* A document holds at most 1 MiB (https://docs.cloud.google.com/firestore/quotas).
* Transactions that clash are turned away with ``ABORTED``, to be retried after growing pauses
  (https://docs.cloud.google.com/firestore/native/docs/understand-error-codes). The library retries only a refused
  commit, at once, and not a read turned away inside the transaction (``google/cloud/firestore_v1/transaction.py``),
  so this module waits and tries the whole transaction again.
"""

from __future__ import annotations

import logging
import random
import threading
import time
from collections.abc import Callable
from typing import Any

from google.api_core.exceptions import Aborted, AlreadyExists
from google.cloud import firestore
from google.cloud.firestore_v1.base_query import FieldFilter

from .db import Database, Exists, Result, Transaction, Value, valid_key

log = logging.getLogger(__name__)
BODY = "body"
COMMIT_ATTEMPTS = 3  # the library's own immediate retries in each round
ROUNDS = 6  # rounds of those, with a pause before each one after the first
PAUSE_S = 0.2  # the longest first pause; it doubles each round (0.2, 0.4, 0.8, 1.6, 3.2 s)


class _FirestoreTransaction(Transaction):
    def __init__(self, client: Any, transaction: Any) -> None:
        self._client = client
        self._transaction = transaction

    def _ref(self, collection: str, key: str) -> Any:
        if not valid_key(key):
            raise ValueError(f"Not a document key: {key!r}")
        return self._client.collection(collection).document(key)

    def get(self, collection: str, key: str) -> str | None:
        if not valid_key(key):
            return None
        return _body(self._ref(collection, key).get(transaction=self._transaction))

    def create(self, collection: str, key: str, body: str, **fields: Value) -> None:
        self._transaction.create(self._ref(collection, key), {**fields, BODY: body})

    def put(self, collection: str, key: str, body: str, **fields: Value) -> None:
        self._transaction.set(self._ref(collection, key), {**fields, BODY: body})

    def delete(self, collection: str, key: str) -> None:
        self._transaction.delete(self._ref(collection, key))


def _clashed(exc: BaseException) -> bool:
    """Turned away because of another transaction: as ``ABORTED``, or as the library's own error caused by it."""
    return isinstance(exc, Aborted) or isinstance(exc.__cause__, Aborted)


def _body(snapshot: Any) -> str | None:
    return str(snapshot.get(BODY)) if snapshot.exists else None


class FirestoreDatabase(Database):
    def __init__(self, project: str, database: str) -> None:
        """Signs in as the computer's own service account. ``FIRESTORE_EMULATOR_HOST`` points it at a test copy."""
        self._client = firestore.Client(project=project, database=database)
        # One change at a time from this website, as with SQLite: its own requests would otherwise turn each other
        # away. Firestore still settles changes made by another copy, which exists briefly while one is replaced.
        self._one_at_a_time = threading.Lock()

    def get(self, collection: str, key: str) -> str | None:
        if not valid_key(key):
            return None
        return _body(self._client.collection(collection).document(key).get())

    def _query(self, collection: str, tests: list[tuple[str, str, Value]]) -> list[str]:
        query: Any = self._client.collection(collection)
        for field, operator, value in tests:
            query = query.where(filter=FieldFilter(field, operator, value))
        return [str(snapshot.get(BODY)) for snapshot in query.stream()]

    def find(self, collection: str, **fields: Value) -> list[str]:
        return self._query(collection, [(field, "==", value) for field, value in fields.items()])

    def older(self, collection: str, field: str, than: str) -> list[str]:
        return self._query(collection, [(field, "<", than)])

    def transaction(self, work: Callable[[Transaction], Result]) -> Result:
        @firestore.transactional
        def run(transaction: Any) -> Result:
            return work(_FirestoreTransaction(self._client, transaction))

        with self._one_at_a_time:
            return self._until_it_is_taken(run)

    def _until_it_is_taken(self, run: Callable[[Any], Result]) -> Result:
        for round_number in range(ROUNDS - 1):
            try:
                return self._run(run)
            except (Aborted, ValueError) as exc:
                if not _clashed(exc):
                    raise
                log.info("a database change clashed with another; trying again (%d)", round_number + 1)
                # A random part of the pause, so that those which clashed do not all come back at once.
                time.sleep(random.uniform(0, PAUSE_S * 2 ** round_number))
        return self._run(run)

    def _run(self, run: Callable[[Any], Result]) -> Result:
        try:
            return run(self._client.transaction(max_attempts=COMMIT_ATTEMPTS))
        except AlreadyExists as exc:
            raise Exists(str(exc.message)) from None
