"""The session-level advisory lock in a real PostgreSQL (ADR-0019).

The promises checked here: a second run of one PR waits for the first, no transaction stays open
while the lock is held, the lock is released after an error, and a wait over the limit fails
without leaving its limit on the pooled connection.
"""

import logging
import threading
import time
from collections.abc import Iterator
from dataclasses import replace

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import OperationalError

from prdrift.adapters.storage.pull_request_locks import (
    PostgresPullRequestLock,
    make_advisory_lock_id,
)
from prdrift.application.pull_request_lock import PullRequestLockKey
from tests.integration.conftest import CONNECT_TIMEOUT_SECONDS, TEST_DATABASE_URL
from tests.unit.test_process_pull_request_event import (
    FULL_ANSWER,
    SlowFakeLLMClient,
    make_comment_event,
    make_file_storage,
    make_github,
    make_pull_request_event,
    run_event,
)

# The PR of the webhook tests: repository 1296269, number 7, the local tenant.
KEY = PullRequestLockKey(tenant_id="local", repository_id=1296269, pull_request_number=7)


@pytest.fixture
def engine(migrated_database: Engine) -> Iterator[Engine]:
    """Return an engine of its own, so the pool holds only this test's connections."""
    # migrated_database only proves that the test database is there and empty.
    engine = create_engine(
        TEST_DATABASE_URL, connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS}
    )
    yield engine
    engine.dispose()


def is_lock_free(engine: Engine, key: PullRequestLockKey) -> bool:
    """Say whether another session can take the PR's lock now; it is released again at once."""
    lock_id = make_advisory_lock_id(key)
    with engine.connect() as connection:
        is_taken = connection.execute(
            text("SELECT pg_try_advisory_lock(:lock_id)"), {"lock_id": lock_id}
        ).scalar_one()
        if is_taken:
            connection.execute(text("SELECT pg_advisory_unlock(:lock_id)"), {"lock_id": lock_id})
        connection.commit()
    return is_taken


def read_lock_holder_state(engine: Engine, key: PullRequestLockKey) -> str:
    """Return the pg_stat_activity state of the session that holds the PR's advisory lock."""
    lock_id = make_advisory_lock_id(key)
    # pg_locks shows a bigint key as two 32-bit halves: classid is the high one, objid the low.
    high_half = (lock_id >> 32) & 0xFFFFFFFF
    low_half = lock_id & 0xFFFFFFFF
    with engine.connect() as connection:
        return connection.execute(
            text(
                "SELECT activity.state FROM pg_locks AS locks "
                "JOIN pg_stat_activity AS activity ON activity.pid = locks.pid "
                "WHERE locks.locktype = 'advisory' AND locks.granted "
                "AND locks.classid::bigint = :high_half AND locks.objid::bigint = :low_half"
            ),
            {"high_half": high_half, "low_half": low_half},
        ).scalar_one()


def test_a_second_run_of_the_same_pull_request_waits_for_the_first(engine):
    pull_request_lock = PostgresPullRequestLock(engine)
    events: list[str] = []
    first_run_holds_the_lock = threading.Event()

    def first_run():
        with pull_request_lock.hold(KEY):
            first_run_holds_the_lock.set()
            events.append("first started")
            time.sleep(0.5)
            events.append("first finished")

    def second_run():
        first_run_holds_the_lock.wait()
        with pull_request_lock.hold(KEY):
            events.append("second started")

    threads = [threading.Thread(target=first_run), threading.Thread(target=second_run)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert events == ["first started", "first finished", "second started"]
    assert is_lock_free(engine, KEY)


def test_no_transaction_stays_open_while_the_lock_is_held(engine):
    pull_request_lock = PostgresPullRequestLock(engine)

    with pull_request_lock.hold(KEY):
        # "idle in transaction" would keep a snapshot open during the LLM call.
        assert read_lock_holder_state(engine, KEY) == "idle"
        assert not is_lock_free(engine, KEY)

    assert is_lock_free(engine, KEY)


def test_the_lock_is_released_when_the_run_raises(engine):
    pull_request_lock = PostgresPullRequestLock(engine)

    with pytest.raises(RuntimeError), pull_request_lock.hold(KEY):
        raise RuntimeError("the check failed")

    assert is_lock_free(engine, KEY)


def test_a_wait_over_the_limit_fails_and_leaves_no_limit_on_the_connection(migrated_database):
    # One pooled connection for the waiting side, so the next query reuses the very same one.
    waiting_engine = create_engine(
        TEST_DATABASE_URL,
        connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
        pool_size=1,
        max_overflow=0,
    )
    holding_engine = create_engine(
        TEST_DATABASE_URL, connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS}
    )
    is_block_run = False
    try:
        with PostgresPullRequestLock(holding_engine).hold(KEY):
            waiting_lock = PostgresPullRequestLock(waiting_engine, wait_seconds=0.2)
            with pytest.raises(TimeoutError, match="pull request 7"), waiting_lock.hold(KEY):
                is_block_run = True

        with waiting_engine.connect() as connection:
            lock_timeout = connection.execute(text("SHOW lock_timeout")).scalar_one()
    finally:
        waiting_engine.dispose()
        holding_engine.dispose()

    assert not is_block_run
    # SET LOCAL ended with the waiting transaction: the next user of the connection waits as long
    # as PostgreSQL's default.
    assert lock_timeout == "0"


def test_two_parallel_webhook_runs_pay_once_under_the_advisory_lock(engine, tmp_path):
    github = make_github()
    llm_client = SlowFakeLLMClient(FULL_ANSWER, delay_seconds=0.2)
    storage = replace(
        make_file_storage(tmp_path), pull_request_lock=PostgresPullRequestLock(engine)
    )
    events = [make_pull_request_event(), make_comment_event()]
    threads = [
        threading.Thread(
            target=run_event,
            args=(github, llm_client, tmp_path),
            kwargs={"event": event, "run_id": f"run-{index}", "storage": storage},
        )
        for index, event in enumerate(events)
    ]

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert llm_client.call_count == 2
    assert github.created_comment_count == 1
    assert len(github.published) == 2
    assert is_lock_free(engine, KEY)


def test_a_dropped_holder_connection_ends_the_run_without_an_error(engine):
    pull_request_lock = PostgresPullRequestLock(engine)
    lock_id = make_advisory_lock_id(KEY)

    with pull_request_lock.hold(KEY), engine.connect() as connection:
        # The database drops the holder's connection during the LLM call (a restart, a network
        # cut). Leaving the block must not fail the paid run on the unlock.
        connection.execute(
            text(
                "SELECT pg_terminate_backend(locks.pid) FROM pg_locks AS locks "
                "WHERE locks.locktype = 'advisory' AND locks.granted "
                "AND locks.objid::bigint = :low_half"
            ),
            {"low_half": lock_id & 0xFFFFFFFF},
        )
        connection.commit()

    # The lock died with its connection: the next run gets it at once.
    assert is_lock_free(engine, KEY)


def test_another_database_error_during_the_wait_is_not_called_a_busy_lock(engine):
    # statement_timeout cancels the wait before the lock's own limit: a database error that is
    # not "lock timeout" must reach the caller as it is, not as TimeoutError.
    canceling_engine = create_engine(
        TEST_DATABASE_URL,
        connect_args={
            "connect_timeout": CONNECT_TIMEOUT_SECONDS,
            "options": "-c statement_timeout=200",
        },
    )
    waiting_lock = PostgresPullRequestLock(canceling_engine, wait_seconds=10)
    try:
        with (
            PostgresPullRequestLock(engine).hold(KEY),
            pytest.raises(OperationalError, match="statement timeout"),
            waiting_lock.hold(KEY),
        ):
            pass
    finally:
        canceling_engine.dispose()


def test_a_waiting_run_says_so_in_the_log(engine, caplog):
    holder_lock = PostgresPullRequestLock(engine)
    waiting_lock = PostgresPullRequestLock(engine, wait_seconds=0.2)

    with (
        caplog.at_level(logging.INFO),
        holder_lock.hold(KEY),
        pytest.raises(TimeoutError),
        waiting_lock.hold(KEY),
    ):
        pass

    assert "pull request 7 of repository 1296269: waiting for an earlier run" in caplog.text
