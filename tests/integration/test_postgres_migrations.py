"""The migrations on a real PostgreSQL: upgrade, the schema against the models, downgrade.

The database comes from the migrated_database fixture (tests/integration/conftest.py). The tests
of keys and checks at work are in test_postgres_constraints.py.
"""

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Engine, inspect, select
from sqlalchemy.orm import Session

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
