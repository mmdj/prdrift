"""The in-process PullRequestLock: one run per PR, others wait, the lock is released on errors."""

import logging
import threading
import time

import pytest

from prdrift.adapters.storage.pull_request_locks import (
    InProcessPullRequestLock,
    make_advisory_lock_id,
)
from prdrift.application.pull_request_lock import PullRequestLockKey

KEY = PullRequestLockKey(tenant_id="local", repository_id=1296269, pull_request_number=7)
OTHER_PULL_REQUEST_KEY = PullRequestLockKey(
    tenant_id="local", repository_id=1296269, pull_request_number=8
)


def test_a_second_run_of_the_same_pull_request_waits_for_the_first(caplog):
    pull_request_lock = InProcessPullRequestLock()
    events: list[str] = []
    first_run_holds_the_lock = threading.Event()

    def first_run():
        with pull_request_lock.hold(KEY):
            first_run_holds_the_lock.set()
            events.append("first started")
            time.sleep(0.2)
            events.append("first finished")

    def second_run():
        first_run_holds_the_lock.wait()
        with pull_request_lock.hold(KEY):
            events.append("second started")

    threads = [threading.Thread(target=first_run), threading.Thread(target=second_run)]
    with caplog.at_level(logging.INFO):
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)

    assert events == ["first started", "first finished", "second started"]
    # Without this line a run that waited minutes would look like a slow model in the log.
    assert "pull request 7 of repository 1296269: waiting for an earlier run" in caplog.text


def test_a_run_that_gets_the_lock_at_once_logs_no_wait(caplog):
    pull_request_lock = InProcessPullRequestLock()

    with caplog.at_level(logging.INFO), pull_request_lock.hold(KEY):
        pass

    assert "waiting" not in caplog.text


def test_another_pull_request_does_not_wait():
    pull_request_lock = InProcessPullRequestLock(wait_seconds=0.1)

    # The second hold() would raise TimeoutError if the two PRs shared a lock.
    with pull_request_lock.hold(KEY), pull_request_lock.hold(OTHER_PULL_REQUEST_KEY):
        pass


def test_the_lock_is_released_when_the_run_raises():
    pull_request_lock = InProcessPullRequestLock(wait_seconds=0.1)

    with pytest.raises(RuntimeError), pull_request_lock.hold(KEY):
        raise RuntimeError("the check failed")

    # The next run gets the lock at once instead of waiting until the limit.
    with pull_request_lock.hold(KEY):
        pass


def test_a_wait_over_the_limit_raises_and_does_not_run_the_block():
    pull_request_lock = InProcessPullRequestLock(wait_seconds=0.1)
    is_block_run = False
    first_run_holds_the_lock = threading.Event()
    first_run_may_finish = threading.Event()

    def first_run():
        with pull_request_lock.hold(KEY):
            first_run_holds_the_lock.set()
            first_run_may_finish.wait(timeout=5)

    thread = threading.Thread(target=first_run)
    thread.start()
    first_run_holds_the_lock.wait()
    try:
        with pytest.raises(TimeoutError, match="pull request 7"), pull_request_lock.hold(KEY):
            is_block_run = True
    finally:
        first_run_may_finish.set()
        thread.join(timeout=5)

    assert not is_block_run


def test_the_advisory_lock_id_is_a_stable_signed_64_bit_number():
    lock_id = make_advisory_lock_id(KEY)

    # The same in every process (Python's hash() would not be), and it fits PostgreSQL's bigint.
    assert lock_id == make_advisory_lock_id(KEY)
    assert -(2**63) <= lock_id < 2**63
    assert lock_id != make_advisory_lock_id(OTHER_PULL_REQUEST_KEY)
    other_tenant_key = PullRequestLockKey(
        tenant_id="other-company", repository_id=1296269, pull_request_number=7
    )
    assert lock_id != make_advisory_lock_id(other_tenant_key)
