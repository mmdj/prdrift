"""The PullRequestLock port in one server process and in PostgreSQL (ADR-0019).

InProcessPullRequestLock serves the file storage: the files belong to one server process, so a
threading.Lock per PR is enough there. PostgresPullRequestLock holds a session-level advisory lock
on a connection of its own, so it works across server processes that share one database; the
factory gives it an engine without a pool (storage/factory.py get_lock_engine()).

Both first try the lock without waiting, so a run that has to wait says so in the log: otherwise a
check that waited minutes for an earlier run looks like a slow model.
"""

import hashlib
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import SQLAlchemyError

from prdrift.application.pull_request_lock import (
    MAX_LOCK_WAIT_SECONDS,
    PullRequestLock,
    PullRequestLockKey,
)

logger = logging.getLogger(__name__)


class InProcessPullRequestLock(PullRequestLock):
    """One threading.Lock per pull request, for the runs of one server process."""

    def __init__(self, wait_seconds: float = MAX_LOCK_WAIT_SECONDS) -> None:
        """Prepare an empty set of locks; wait_seconds is the longest wait for one PR."""
        self.wait_seconds = wait_seconds
        # One small lock object per PR seen since the server started; they are never removed,
        # because a lock removed while a second run waits on it would let a third run in.
        self.locks_by_key: dict[PullRequestLockKey, threading.Lock] = {}
        # Guards the dict itself: two threads must not create two locks for one new PR.
        self.locks_guard = threading.Lock()

    @contextmanager
    def hold(self, key: PullRequestLockKey) -> Iterator[None]:
        """Wait for this PR's lock, hold it during the with-block, release it in finally."""
        with self.locks_guard:
            pull_request_lock = self.locks_by_key.setdefault(key, threading.Lock())
        is_taken = pull_request_lock.acquire(blocking=False)
        if not is_taken:
            log_waiting_run(key)
            is_taken = pull_request_lock.acquire(timeout=self.wait_seconds)
        if not is_taken:
            raise TimeoutError(
                f"waited {self.wait_seconds:.0f} s for an earlier run of pull request "
                f"{key.pull_request_number}"
            )
        try:
            yield
        finally:
            pull_request_lock.release()


def log_waiting_run(key: PullRequestLockKey) -> None:
    """Say in the log that this run waits for an earlier run of the same PR."""
    logger.info(
        "pull request %d of repository %d: waiting for an earlier run to finish",
        key.pull_request_number,
        key.repository_id,
    )


def make_advisory_lock_id(key: PullRequestLockKey) -> int:
    """Return the number PostgreSQL knows this PR's lock by: the first 8 bytes of a sha256."""
    # Not Python's hash(): it changes from process to process, and every server process must
    # name one PR with the same number. pg_advisory_lock takes a signed 64-bit integer. Two PRs
    # with the same number by chance would only wait for each other; nothing is lost.
    key_text = f"{key.tenant_id}:{key.repository_id}:{key.pull_request_number}"
    digest = hashlib.sha256(key_text.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=True)


class PostgresPullRequestLock(PullRequestLock):
    """A session-level PostgreSQL advisory lock per pull request, on a connection of its own."""

    def __init__(self, engine: Engine, wait_seconds: float = MAX_LOCK_WAIT_SECONDS) -> None:
        """Keep the engine; no connection is opened until a run asks for a lock."""
        self.engine = engine
        self.wait_seconds = wait_seconds

    @contextmanager
    def hold(self, key: PullRequestLockKey) -> Iterator[None]:
        """Wait for this PR's advisory lock, hold it during the with-block, release it in finally.

        No transaction stays open while the lock is held: a session-level lock belongs to the
        connection, not to a transaction, so the slow LLM call keeps no rows or snapshots busy.
        """
        lock_id = make_advisory_lock_id(key)
        # A connection of its own, not a Session of the stores: they open and close their short
        # Sessions during the run, and the lock must live on one connection from start to end.
        with self.engine.connect() as connection:
            # One short transaction only to wait: SET LOCAL ends with it, so the wait limit does
            # not stay on the connection if an engine with a pool lends it out again. The lock
            # itself outlives the commit. A wait over the limit raises "lock timeout" and the
            # block does not run.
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
                    connection.execute(
                        text("SELECT pg_advisory_lock(:lock_id)"), {"lock_id": lock_id}
                    )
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
        # keep this PR locked for hours. invalidate() closes it for good, and PostgreSQL then
        # drops its locks.
        logger.warning("could not release advisory lock %d; closing its connection", lock_id)
        connection.invalidate()
