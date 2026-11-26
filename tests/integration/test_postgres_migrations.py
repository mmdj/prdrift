"""The migrations on a real PostgreSQL: upgrade, the schema against the models, downgrade.

The database comes from the migrated_database fixture (tests/integration/conftest.py). The tests
of keys and checks at work are in test_postgres_constraints.py.
"""

from datetime import UTC, datetime

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.util import CommandError
from sqlalchemy import Engine, inspect, make_url, select, text
from sqlalchemy.orm import Session

from prdrift import config
from prdrift.adapters.storage.postgres import Base, TenantRow


def test_upgrade_creates_the_tables_and_the_local_tenant(migrated_database: Engine):
    table_names = set(inspect(migrated_database).get_table_names())

    assert table_names == {*Base.metadata.tables, "alembic_version"}
    with Session(migrated_database) as session:
        assert session.scalars(select(TenantRow.tenant_id)).all() == ["local"]


def test_database_after_upgrade_matches_the_models(migrated_database: Engine):
    # The same comparison that "alembic revision --autogenerate" makes: an empty list means a new
    # revision would have nothing to do.
    with migrated_database.connect() as connection:
        differences = compare_metadata(MigrationContext.configure(connection), Base.metadata)

    assert differences == []


def test_downgrade_removes_every_table(migrated_database: Engine, alembic_config: Config):
    command.downgrade(alembic_config, "base")
    try:
        assert inspect(migrated_database).get_table_names() == ["alembic_version"]
    finally:
        # Put the tables back even if the assert failed: the next tests need them.
        command.upgrade(alembic_config, "head")


def test_deliveries_stored_before_the_status_existed_count_as_done(
    migrated_database: Engine, alembic_config: Config
):
    # Before revision 0006 an id meant "seen"; those runs ended long ago.
    received_at = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    command.downgrade(alembic_config, "0005")
    try:
        with migrated_database.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO webhook_deliveries (delivery_id, tenant_id, event, received_at) "
                    "VALUES ('old-delivery', 'local', 'pull_request', :received_at)"
                ),
                {"received_at": received_at},
            )
    finally:
        command.upgrade(alembic_config, "head")
    try:
        with migrated_database.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT status, updated_at FROM webhook_deliveries "
                    "WHERE delivery_id = 'old-delivery'"
                )
            ).one()
        assert (row.status, row.updated_at) == ("done", received_at)
    finally:
        with migrated_database.begin() as connection:
            connection.execute(
                text("DELETE FROM webhook_deliveries WHERE delivery_id = 'old-delivery'")
            )


def test_wrong_password_fails_with_one_message_that_is_not_about_the_container(
    migrated_database: Engine, alembic_config: Config, monkeypatch: pytest.MonkeyPatch
):
    # The database answers here, so a refusal must not send people to "docker start".
    wrong_password_url = make_url(migrated_database.url).set(password="not-the-password")
    monkeypatch.setattr(
        config, "DATABASE_URL", wrong_password_url.render_as_string(hide_password=False)
    )

    with pytest.raises(CommandError, match="refused the connection") as error:
        command.current(alembic_config)

    assert "docker start" not in str(error.value)
    assert "not-the-password" not in str(error.value)
