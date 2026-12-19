import pytest
from sqlalchemy import Engine
from sqlalchemy.pool import NullPool

from prdrift import config
from prdrift.adapters.storage.factory import (
    make_check_cache,
    make_delivery_log,
    make_ledger,
    make_pull_request_lock,
    make_search_query_cache,
    make_snapshot_store,
)
from prdrift.adapters.storage.local_files import (
    FileCheckCache,
    FileDeliveryLog,
    FileSearchQueryCache,
    LocalFileStore,
)
from prdrift.adapters.storage.postgres import PostgresSnapshotStore
from prdrift.adapters.storage.postgres_records import (
    PostgresCheckCache,
    PostgresDeliveryLog,
    PostgresLedger,
    PostgresSearchQueryCache,
)
from prdrift.adapters.storage.pull_request_locks import (
    InProcessPullRequestLock,
    PostgresPullRequestLock,
)
from prdrift.application.accounting import LEDGER_FILE_NAME, JsonLinesLedger

# Never connected to: an engine opens no connection until its first query.
UNUSED_DATABASE_URL = "postgresql+psycopg://prdrift:secret@127.0.0.1:1/prdrift"


def test_files_gives_the_file_store_in_the_data_folder(tmp_path):
    store = make_snapshot_store("files", tmp_path)

    assert isinstance(store, LocalFileStore)
    assert store.data_dir == tmp_path


def test_postgres_gives_the_postgres_store_without_connecting(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", UNUSED_DATABASE_URL)

    store = make_snapshot_store("postgres", tmp_path)

    assert isinstance(store, PostgresSnapshotStore)
    assert isinstance(store.bind, Engine)
    assert store.bind.url.port == 1


def test_postgres_without_a_database_url_fails_before_any_work(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", None)

    with pytest.raises(ValueError, match="PRDRIFT_DATABASE_URL is not set"):
        make_snapshot_store("postgres", tmp_path)


def test_unknown_storage_is_refused(tmp_path):
    with pytest.raises(ValueError, match="unknown storage 'sqlite'; allowed: files, postgres"):
        make_snapshot_store("sqlite", tmp_path)


def test_files_gives_the_file_ledger_cache_and_delivery_log(tmp_path):
    ledger = make_ledger("files", tmp_path)

    assert isinstance(ledger, JsonLinesLedger)
    assert ledger.path == tmp_path / LEDGER_FILE_NAME
    assert isinstance(make_check_cache("files", tmp_path), FileCheckCache)
    assert isinstance(make_delivery_log("files", tmp_path), FileDeliveryLog)
    assert isinstance(make_search_query_cache("files", tmp_path), FileSearchQueryCache)


def test_postgres_stores_share_one_engine(tmp_path, monkeypatch):
    # One connection pool for the process, not one per store.
    monkeypatch.setattr(config, "DATABASE_URL", UNUSED_DATABASE_URL)

    ledger = make_ledger("postgres", tmp_path)
    check_cache = make_check_cache("postgres", tmp_path)
    delivery_log = make_delivery_log("postgres", tmp_path)
    search_query_cache = make_search_query_cache("postgres", tmp_path)

    assert isinstance(ledger, PostgresLedger)
    assert isinstance(search_query_cache, PostgresSearchQueryCache)
    assert search_query_cache.bind is ledger.bind
    assert isinstance(check_cache, PostgresCheckCache)
    assert isinstance(delivery_log, PostgresDeliveryLog)
    assert ledger.bind is check_cache.bind is delivery_log.bind
    snapshot_store = make_snapshot_store("postgres", tmp_path)
    assert isinstance(snapshot_store, PostgresSnapshotStore)
    assert ledger.bind is snapshot_store.bind


def test_postgres_ledger_without_a_database_url_fails_before_any_work(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", None)

    with pytest.raises(ValueError, match="PRDRIFT_DATABASE_URL is not set"):
        make_ledger("postgres", tmp_path)


def test_postgres_lock_gets_an_engine_without_a_pool(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", UNUSED_DATABASE_URL)

    pull_request_lock = make_pull_request_lock("postgres")

    # A pool shared with the stores would run out of connections while runs hold their locks.
    assert isinstance(pull_request_lock, PostgresPullRequestLock)
    assert isinstance(pull_request_lock.engine.pool, NullPool)
    check_cache = make_check_cache("postgres", tmp_path)
    assert isinstance(check_cache, PostgresCheckCache)
    assert pull_request_lock.engine is not check_cache.bind


def test_files_gives_the_in_process_lock():
    assert isinstance(make_pull_request_lock("files"), InProcessPullRequestLock)
