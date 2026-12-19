"""Builds the stores that PRDRIFT_STORAGE names, for the entry points.

"files" (the default) keeps everything under data/; "postgres" keeps snapshots, their embedded
sections, requirements, decisions, the ledger, the check cache, the search queries, the webhook
deliveries, our PR comments, the finished runs and the PR merges in the database at PRDRIFT_DATABASE_URL. Files keep no run history. The copies
of repository PRDs stay files in both (draft decision D-10).
"""

from abc import abstractmethod
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from sqlalchemy import Engine, create_engine
from sqlalchemy.pool import NullPool

from prdrift import config
from prdrift.adapters.storage.delivery_status import FinishedDeliveryStatus
from prdrift.adapters.storage.local_files import (
    FileCheckCache,
    FileDeliveryLog,
    FilePullRequestCommentStore,
    FileSearchQueryCache,
    LocalFileStore,
)
from prdrift.adapters.storage.postgres import PostgresSnapshotStore
from prdrift.adapters.storage.postgres_records import (
    PostgresCheckCache,
    PostgresDeliveryLog,
    PostgresLedger,
    PostgresPullRequestCommentStore,
    PostgresRunHistory,
    PostgresSearchQueryCache,
)
from prdrift.adapters.storage.postgres_section_index import PostgresSectionIndex
from prdrift.adapters.storage.pull_request_locks import (
    InProcessPullRequestLock,
    PostgresPullRequestLock,
)
from prdrift.application.accounting import LEDGER_FILE_NAME, JsonLinesLedger, Ledger
from prdrift.application.check_cache import CheckCache
from prdrift.application.publisher import PullRequestCommentStore
from prdrift.application.pull_request_lock import PullRequestLock
from prdrift.application.run_history import RunHistory
from prdrift.application.search_queries import SearchQueryCache
from prdrift.application.section_index import SectionIndex
from prdrift.application.snapshot_store import SnapshotStore

# Without a timeout psycopg on Windows waits forever for a stopped database container.
DATABASE_CONNECT_TIMEOUT_SECONDS = 5


class DeliveryLog(Protocol):
    """The webhook deliveries seen and the state of their runs (AP-7), as files or as a table.

    Not a port of application/: only the webhook entry point uses it, so it lives here.
    """

    @abstractmethod
    def remember_delivery(
        self, tenant_id: str, *, delivery_id: str, event: str, action: str | None
    ) -> bool:
        """Claim the delivery for a run; return False when it is a duplicate.

        A storage that is not available raises SQLAlchemyError (table) or StorageWriteError (file).
        """
        ...

    @abstractmethod
    def refresh_delivery(self, tenant_id: str, *, delivery_id: str) -> None:
        """Set the time of a "received" delivery to now; a failed write raises StorageWriteError."""
        ...

    @abstractmethod
    def finish_delivery(
        self, tenant_id: str, *, delivery_id: str, status: FinishedDeliveryStatus
    ) -> None:
        """Mark the delivery's run done or failed; a failed write raises StorageWriteError."""
        ...

    @abstractmethod
    def delete_old_deliveries(self) -> int:
        """Delete the deliveries that no longer matter and return how many went."""
        ...


# One engine per database URL for the whole process: an engine holds a pool of connections, and
# the stores below share it instead of opening one pool each.
@lru_cache
def get_database_engine(database_url: str) -> Engine:
    """Return the engine for this URL, built on the first call; it opens no connection yet."""
    return create_engine(
        database_url, connect_args={"connect_timeout": DATABASE_CONNECT_TIMEOUT_SECONDS}
    )


# A second engine for the per-PR locks, without a pool (ADR-0019). A run holds its lock
# connection for minutes; from the shared pool, 15 such runs would take every connection, and the
# stores of the runs holding a lock could not get one. NullPool opens a new connection per run and
# really closes it at the end, so a lock can never go back into a pool with the connection.
@lru_cache
def get_lock_engine(database_url: str) -> Engine:
    """Return the engine for the PR and document locks: one new connection per hold, closed after."""
    return create_engine(
        database_url,
        poolclass=NullPool,
        connect_args={"connect_timeout": DATABASE_CONNECT_TIMEOUT_SECONDS},
    )


def connect_to_database() -> Engine:
    """Return the engine for PRDRIFT_DATABASE_URL; fail fast when the URL is not set."""
    # read_database_url() raises ValueError before any LLM call. The first query connects.
    return get_database_engine(config.read_database_url())


def is_postgres_storage(storage: str) -> bool:
    """Say whether storage names Postgres; raise ValueError for a name that is neither kind."""
    # config refuses other values at import; this guards a caller that passes its own text.
    if storage not in config.STORAGE_KINDS:
        raise ValueError(f"unknown storage {storage!r}; allowed: {', '.join(config.STORAGE_KINDS)}")
    return storage == "postgres"


def make_snapshot_store(storage: str, data_dir: Path) -> SnapshotStore:
    """Return the file store under data_dir, or the Postgres store at PRDRIFT_DATABASE_URL."""
    if is_postgres_storage(storage):
        return PostgresSnapshotStore(connect_to_database())
    else:
        return LocalFileStore(data_dir)


def make_check_cache(storage: str, data_dir: Path) -> CheckCache:
    """Return the exact check cache: files under data_dir/check_cache, or the table check_cache."""
    if is_postgres_storage(storage):
        return PostgresCheckCache(connect_to_database())
    else:
        return FileCheckCache(data_dir)


def make_search_query_cache(storage: str, data_dir: Path) -> SearchQueryCache:
    """Return the search query cache: files under data_dir/search_queries, or that table."""
    if is_postgres_storage(storage):
        return PostgresSearchQueryCache(connect_to_database())
    else:
        return FileSearchQueryCache(data_dir)


def make_ledger(storage: str, data_dir: Path) -> Ledger:
    """Return the LLM ledger: data_dir/ledger.jsonl, or the table llm_calls."""
    if is_postgres_storage(storage):
        return PostgresLedger(connect_to_database())
    else:
        return JsonLinesLedger(data_dir / LEDGER_FILE_NAME)


def make_delivery_log(storage: str, data_dir: Path) -> DeliveryLog:
    """Return the webhook delivery log: data_dir/webhook_deliveries.jsonl, or its table."""
    if is_postgres_storage(storage):
        return PostgresDeliveryLog(connect_to_database())
    else:
        return FileDeliveryLog(data_dir)


def make_pull_request_comment_store(storage: str, data_dir: Path) -> PullRequestCommentStore:
    """Return where our PR comments are kept: data_dir/pull_request_comments, or their table."""
    if is_postgres_storage(storage):
        return PostgresPullRequestCommentStore(connect_to_database())
    else:
        return FilePullRequestCommentStore(data_dir)


def make_run_history(storage: str) -> RunHistory | None:
    """Return the run and merge history in its tables, or None: files keep no history."""
    if is_postgres_storage(storage):
        return PostgresRunHistory(connect_to_database())
    else:
        return None


def make_section_index(storage: str) -> SectionIndex | None:
    """Return the index of embedded PRD sections, or None: files keep no document versions."""
    if is_postgres_storage(storage):
        return PostgresSectionIndex(connect_to_database())
    else:
        return None


def make_pull_request_lock(storage: str) -> PullRequestLock:
    """Return the PR and document lock: a threading.Lock per key here, or a Postgres advisory lock.

    Build it once per process (the API caches it): a new in-process lock per delivery would let
    every run in.
    """
    if is_postgres_storage(storage):
        return PostgresPullRequestLock(get_lock_engine(config.read_database_url()))
    else:
        return InProcessPullRequestLock()
