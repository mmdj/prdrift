"""The PullRequestLock port in one server process and in PostgreSQL (ADR-0019).

Both hold a pull request during a check and a document during an ingest; the key says which.

InProcessPullRequestLock serves the file storage: the files belong to one server process, so a
threading.Lock per key is enough there. PostgresPullRequestLock holds a session-level advisory lock
on a connection of its own, so it works across server processes that share one database; the
factory gives it an engine without a pool (storage/factory.py get_lock_engine()).

Both first try the lock without waiting, so a run that has to wait says so in the log: otherwise a
check that waited minutes for an earlier run looks like a slow model. A wait over the limit raises
TimeoutError in both, so a caller handles one error whatever the storage.
"""

import hashlib
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from psycopg.errors import LockNotAvailable
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from prdrift.application.pull_request_lock import (
    MAX_LOCK_WAIT_SECONDS,
    LockKey,
    PullRequestLock,
)

logger = logging.getLogger(__name__)


class InProcessPullRequestLock(PullRequestLock):
    """One threading.Lock per pull request or document, for the runs of one server process."""

    def __init__(self, wait_seconds: float = MAX_LOCK_WAIT_SECONDS) -> None:
        """Prepare an empty set of locks; wait_seconds is the longest wait for one key."""
        self.wait_seconds = wait_seconds
        # One small lock object per key seen since the server started; they are never removed,
        # because a lock removed while a second run waits on it would let a third run in.
        self.locks_by_key: dict[LockKey, threading.Lock] = {}
        # Guards the dict itself: two threads must not create two locks for one new key.
        self.locks_guard = threading.Lock()

    @contextmanager
    def hold(self, key: LockKey) -> Iterator[None]:
        """Wait for this key's lock, hold it during the with-block, release it in finally."""
        with self.locks_guard:
            key_lock = self.locks_by_key.setdefault(key, threading.Lock())
        is_taken = key_lock.acquire(blocking=False)
        if not is_taken:
            log_waiting_run(key)
            is_taken = key_lock.acquire(timeout=self.wait_seconds)
        if not is_taken:
            raise make_lock_wait_error(key, self.wait_seconds)
        try:
            yield
        finally:
            key_lock.release()


def log_waiting_run(key: LockKey) -> None:
    """Say in the log that this run waits for an earlier run of the same PR or document."""
    logger.info("%s: waiting for an earlier run to finish", key.describe())


def make_lock_wait_error(key: LockKey, wait_seconds: float) -> TimeoutError:
    """Return the error of a wait over the limit, with the same text in both lock versions."""
    return TimeoutError(f"waited {wait_seconds:.0f} s for an earlier run of {key.describe()}")


def make_advisory_lock_id(key: LockKey) -> int:
    """Return the number PostgreSQL knows this key's lock by: the first 8 bytes of a sha256."""
    # Not Python's hash(): it changes from process to process, and every server process must
    # name one key with the same number. pg_advisory_lock takes a signed 64-bit integer. Two keys
    # with the same number by chance would only wait for each other; nothing is lost.
    digest = hashlib.sha256(key.make_lock_text().encode("utf-8")).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=True)


class PostgresPullRequestLock(PullRequestLock):
    """A session-level PostgreSQL advisory lock per PR or document, on a connection of its own."""

    def __init__(self, engine: Engine, wait_seconds: float = MAX_LOCK_WAIT_SECONDS) -> None:
        """Keep the engine; no connection is opened until a run asks for a lock."""
        self.engine = engine
        self.wait_seconds = wait_seconds

    @contextmanager
    def hold(self, key: LockKey) -> Iterator[None]:
        """Wait for this key's advisory lock, hold it during the with-block, release it in finally.

        No transaction stays open while the lock is held: a session-level lock belongs to the
        connection, not to a transaction, so the slow LLM call keeps no rows or snapshots busy.
        """
        lock_id = make_advisory_lock_id(key)
        # A connection of its own, not a Session of the stores: they open and close their short
        # Sessions during the run, and the lock must live on one connection from start to end.
        with self.engine.connect() as connection:
            # One short transaction only to wait: SET LOCAL ends with it, so the wait limit does
            # not stay on the connection if an engine with a pool lends it out again. The lock
            # itself outlives the commit. A wait over the limit raises TimeoutError and the block
            # does not run.
            with connection.begin():
                is_taken = connection.execute(
                    text("SELECT pg_try_advisory_lock(:lock_id)"), {"lock_id": lock_id}
                ).scalar_one()
                if not is_taken:
                    log_waiting_run(key)
                    connection.execute(
                        text("SELECT set_config('lock_timeout', :wait_limit, true)"),
                        {"wait_limit": f"{int(self.wait_seconds * 1000)}ms"},
                    )
                    try:
                        connection.execute(
                            text("SELECT pg_advisory_lock(:lock_id)"), {"lock_id": lock_id}
                        )
                    except OperationalError as error:
                        # "lock timeout" arrives as OperationalError, the same class as a stopped
                        # database; without this a caller would report a busy lock as "cannot
                        # reach the database".
                        if isinstance(error.orig, LockNotAvailable):
                            raise make_lock_wait_error(key, self.wait_seconds) from error
                        else:
                            raise
            try:
                yield
            finally:
                release_advisory_lock(connection, lock_id)


def release_advisory_lock(connection: Connection, lock_id: int) -> None:
    """Release the advisory lock; if that fails, close the connection so the lock dies with it."""
    try:
        with connection.begin():
            is_released = connection.execute(
                text("SELECT pg_advisory_unlock(:lock_id)"), {"lock_id": lock_id}
            ).scalar_one()
        if not is_released:
            logger.warning("advisory lock %d was not held when the run released it", lock_id)
    except SQLAlchemyError:
        # Most often the database already dropped the connection, and its lock with it. If not,
        # a connection that still holds the lock must not be lent out again by a pool: it would
        # keep this PR or document locked for hours. invalidate() closes it for good, and
        # PostgreSQL then drops its locks.
        logger.warning("could not release advisory lock %d; closing its connection", lock_id)
        connection.invalidate()
