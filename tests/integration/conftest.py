"""Fixtures for the tests that need a real PostgreSQL database.

The database is named in PRDRIFT_TEST_DATABASE_URL and must be empty: a separate database, for
example "prdrift_test" in the local container (docs/USAGE.md, "Run the database"). The migrations run
once per test session; every test then works inside a transaction that is rolled back, so no test
sees the rows of another one.

Without the URL, or without a running database, these tests are skipped, so "uv run pytest" works
on a machine without Docker. CI sets PRDRIFT_TEST_DATABASE_REQUIRED=1: there a missing or
unreachable database fails the run instead, so the tests can never pass by being skipped.
"""

import os
from collections.abc import Iterator
from pathlib import Path
from typing import NoReturn

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, create_engine, inspect
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from prdrift import config

TEST_DATABASE_URL = os.environ.get("PRDRIFT_TEST_DATABASE_URL") or None
IS_TEST_DATABASE_REQUIRED = os.environ.get("PRDRIFT_TEST_DATABASE_REQUIRED") == "1"
ALEMBIC_DIR = Path(__file__).parents[2] / "alembic"
# Without a timeout psycopg on Windows waits forever for a stopped container (nothing listens on
# the port), so the run hangs instead of skipping.
CONNECT_TIMEOUT_SECONDS = 5


def skip_or_fail(reason: str) -> NoReturn:
    """Skip the database tests, or fail them where a database is required (CI).

    NoReturn: both pytest.skip() and pytest.fail() raise, so the caller's next line never runs.
    """
    if IS_TEST_DATABASE_REQUIRED:
        pytest.fail(f"{reason} (PRDRIFT_TEST_DATABASE_REQUIRED=1)")
    else:
        pytest.skip(reason)


@pytest.fixture(scope="session")
def alembic_config() -> Config:
    """Return an Alembic config without alembic.ini, whose logging setup would replace pytest's."""
    alembic_config = Config()
    alembic_config.set_main_option("script_location", str(ALEMBIC_DIR))
    return alembic_config


@pytest.fixture(scope="session")
def migrated_database(alembic_config: Config) -> Iterator[Engine]:
    """Upgrade the empty test database to the newest revision once; downgrade it at the end.

    Error messages here never show the URL: it holds the password.
    """
    if TEST_DATABASE_URL is None:
        skip_or_fail("PRDRIFT_TEST_DATABASE_URL is not set")
    if config.DATABASE_PASSWORD_PLACEHOLDER in TEST_DATABASE_URL:
        # A config mistake, not a stopped database: fail even outside CI.
        pytest.fail(
            f"PRDRIFT_TEST_DATABASE_URL still contains {config.DATABASE_PASSWORD_PLACEHOLDER}"
        )

    engine = create_engine(
        TEST_DATABASE_URL, connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS}
    )
    try:
        with engine.connect():
            pass
    except OperationalError:
        engine.dispose()
        skip_or_fail(
            "cannot connect to the database in PRDRIFT_TEST_DATABASE_URL: "
            "is it running, and are its name and password right?"
        )

    # "alembic downgrade base" keeps Alembic's own table, empty, so a database left by an earlier
    # run still counts as empty. Any other table means it is not a test database: refuse it,
    # because the session ends with a downgrade that drops every table.
    existing_tables = set(inspect(engine).get_table_names()) - {"alembic_version"}
    if existing_tables:
        engine.dispose()
        # Tables left by a run that was killed before its downgrade. The hint names the test
        # database on purpose: "alembic downgrade base" would drop the tables of the real one,
        # because alembic/env.py reads PRDRIFT_DATABASE_URL.
        pytest.fail(
            f"the test database must be empty, it has: {sorted(existing_tables)}; if a killed "
            "test run left them, recreate it: docker exec prdrift-db dropdb -U prdrift "
            "prdrift_test, then createdb as in docs/USAGE.md"
        )

    # alembic/env.py reads the URL through config, so the test database replaces the real one.
    # MonkeyPatch.context(): the monkeypatch fixture lives for one test only, this one for the
    # whole session.
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(config, "DATABASE_URL", TEST_DATABASE_URL)
        command.upgrade(alembic_config, "head")
        yield engine
        command.downgrade(alembic_config, "base")
    engine.dispose()


@pytest.fixture
def connection(migrated_database: Engine) -> Iterator[Connection]:
    """Return a connection inside a transaction that is rolled back after the test."""
    connection = migrated_database.connect()
    transaction = connection.begin()
    yield connection
    transaction.rollback()
    connection.close()


@pytest.fixture
def session(connection: Connection) -> Iterator[Session]:
    """Return a Session inside the test's transaction, which is rolled back after the test.

    join_transaction_mode="create_savepoint": the Session works in a SAVEPOINT inside the outer
    transaction, so a test that expects an IntegrityError leaves the outer transaction usable,
    and the final rollback still removes every row the test wrote.
    """
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    yield session
    session.close()
