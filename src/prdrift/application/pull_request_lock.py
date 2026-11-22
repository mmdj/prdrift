"""One check of a pull request at a time: the PullRequestLock port (AP-7, PRD F-14).

Two deliveries of one PR (a push and "/drift check" a few seconds apart) run in two worker
threads. Without a lock both miss the check cache and both pay the model, both create a PR comment
on the first check, and an older head that finishes last overwrites the newer comment. Under the
lock the second run waits: it then finds the cache entry of the first (0 LLM calls) and updates the
same comment, or it checks the newer head.

The storage adapters implement the port: a threading.Lock per PR for the file storage (one server
process), and a session-level PostgreSQL advisory lock for the database (ADR-0019). A claim row
with an expiry replaces the advisory lock when several workers take jobs from a queue.
"""

from abc import abstractmethod
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

# The longest time a run waits for the run before it. A run is bounded by the timeouts of its
# GitHub and LLM calls; a PR with a few PRDs can take several minutes with a slow provider. After
# the wait the run fails with an error in the log and publishes nothing.
MAX_LOCK_WAIT_SECONDS = 30 * 60


@dataclass(frozen=True)
class PullRequestLockKey:
    """The pull request a run holds: the tenant comes first, so no two tenants share a lock."""

    tenant_id: str
    # GitHub's repository id: it stays the same when the repository is renamed.
    repository_id: int
    pull_request_number: int


class PullRequestLock(Protocol):
    """Anything that lets only one run work on a pull request at a time."""

    @abstractmethod
    def hold(self, key: PullRequestLockKey) -> AbstractContextManager[None]:
        """Wait until no other run holds this PR, then hold it until the with-block ends.

        The lock is released also when the block raises. Waiting longer than the adapter's limit
        raises an error, and the block does not run.
        """
        ...
