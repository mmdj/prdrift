"""One run of a pull request, one ingest of a document at a time: the PullRequestLock port (AP-7).

Two deliveries of one PR (a push and "/drift check" a few seconds apart) run in two worker
threads. Without a lock both miss the check cache and both pay the model, both create a PR comment
on the first check, and an older head that finishes last overwrites the newer comment. Under the
lock the second run waits: it then finds the cache entry of the first (0 LLM calls) and updates the
same comment, or it checks the newer head (PRD F-14).

Two runs that ingest one document (two PRs that link one prd: file, or two CLI commands with one
document name) race in the same way: both pay for the extraction, and the second save meets the
first one's rows. The same port holds the document, with a key of its own, around the whole
ingest: the second ingest waits, then finds the stored snapshot and requirements and makes no LLM
call. A prd: file of a repository and a document the CLI registered by name are two documents
(ADR-0017), so their ingests never wait for each other.

The storage adapters implement the port: a threading.Lock per key for the file storage (one
server process), and a session-level PostgreSQL advisory lock for the database (ADR-0019). A claim
row with an expiry replaces the advisory lock when several workers take jobs from a queue.
"""

from abc import abstractmethod
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from prdrift.application.snapshot_store import DocumentKey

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

    def make_lock_text(self) -> str:
        """Return the text that names this lock in every server process."""
        return f"{self.tenant_id}:{self.repository_id}:{self.pull_request_number}"

    def describe(self) -> str:
        """Return the lock's subject for log lines and errors."""
        return f"pull request {self.pull_request_number} of repository {self.repository_id}"


@dataclass(frozen=True)
class DocumentLockKey:
    """The document an ingest holds, inside its tenant."""

    tenant_id: str
    document: DocumentKey

    def make_lock_text(self) -> str:
        """Return the text that names this lock; it never matches the text of a PR lock."""
        # The "document" prefix keeps the two kinds of keys apart. The repository is named by the
        # host's id, like the PR key, so a renamed repository keeps the lock of its documents.
        repository = self.document.repository
        if repository is None:
            repository_text = "-"
        else:
            repository_text = f"{repository.host}:{repository.external_id}"
        return f"document:{self.tenant_id}:{repository_text}:{self.document.name}"

    def describe(self) -> str:
        """Return the lock's subject for log lines and errors."""
        repository = self.document.repository
        if repository is None:
            return f"document {self.document.name}"
        else:
            return f"document {self.document.name} of repository {repository.full_name}"


# What a run can hold. The adapters only need the two methods both keys have.
LockKey = PullRequestLockKey | DocumentLockKey


class PullRequestLock(Protocol):
    """Anything that lets only one run work on a pull request, or ingest a document, at a time."""

    @abstractmethod
    def hold(self, key: LockKey) -> AbstractContextManager[None]:
        """Wait until no other run holds this key, then hold it until the with-block ends.

        The lock is released also when the block raises. Waiting longer than the adapter's limit
        raises an error, and the block does not run.
        """
        ...
