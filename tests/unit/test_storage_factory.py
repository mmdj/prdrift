import pytest

from prdrift import config
from prdrift.adapters.storage.factory import make_snapshot_store
from prdrift.adapters.storage.local_files import LocalFileStore
from prdrift.adapters.storage.postgres import PostgresSnapshotStore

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
    assert store.bind.url.port == 1


def test_postgres_without_a_database_url_fails_before_any_work(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", None)

    with pytest.raises(ValueError, match="PRDRIFT_DATABASE_URL is not set"):
        make_snapshot_store("postgres", tmp_path)


def test_unknown_storage_is_refused(tmp_path):
    with pytest.raises(ValueError, match="unknown storage 'sqlite'; allowed: files, postgres"):
        make_snapshot_store("sqlite", tmp_path)
