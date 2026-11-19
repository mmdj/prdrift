"""Builds the SnapshotStore that PRDRIFT_STORAGE names, for the entry points."""

from pathlib import Path

from sqlalchemy import create_engine

from prdrift import config
from prdrift.adapters.storage.local_files import LocalFileStore
from prdrift.adapters.storage.postgres import PostgresSnapshotStore
from prdrift.application.snapshot_store import SnapshotStore

# Without a timeout psycopg on Windows waits forever for a stopped database container.
DATABASE_CONNECT_TIMEOUT_SECONDS = 5


def make_snapshot_store(storage: str, data_dir: Path) -> SnapshotStore:
    """Return the file store under data_dir, or the Postgres store at PRDRIFT_DATABASE_URL."""
    if storage == "files":
        return LocalFileStore(data_dir)
    if storage == "postgres":
        # read_database_url() fails fast on a missing URL, before any LLM call. The engine opens
        # no connection yet: the first query does.
        engine = create_engine(
            config.read_database_url(),
            connect_args={"connect_timeout": DATABASE_CONNECT_TIMEOUT_SECONDS},
        )
        return PostgresSnapshotStore(engine)
    # config refuses other values at import; this guards a caller that passes its own text.
    raise ValueError(f"unknown storage {storage!r}; allowed: {', '.join(config.STORAGE_KINDS)}")
