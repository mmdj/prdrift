"""Rules of docs/db_schema_draft.md §1 on the table classes, and the first migration against them.

No database is needed: the table classes are compiled to PostgreSQL SQL in memory, and Alembic
prints the SQL of the migration instead of running it ("offline mode").
"""

import io
import re
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import ForeignKeyConstraint, PrimaryKeyConstraint, UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from prdrift import config
from prdrift.adapters.storage.postgres import Base

ALEMBIC_DIR = Path(__file__).parents[2] / "alembic"
# Postgres cuts longer names silently, so two long names could become one.
MAX_POSTGRES_NAME_LENGTH = 63
# Keys that do not start with tenant_id, on purpose (draft §2.2, §2.6).
KEYS_WITHOUT_TENANT_FIRST = {
    # A GitHub repository id is global: a webhook delivery finds the tenant through this key.
    "uq_repositories_host_external_id",
    # requirement_set_id already belongs to one tenant.
    "uq_requirements_requirement_set_id_req_id",
}

POSTGRES_DIALECT = postgresql.dialect()
CREATE_TABLE_PATTERN = re.compile(r"CREATE TABLE (\w+) \((.*?)\n\)", re.DOTALL)
CREATE_INDEX_PATTERN = re.compile(r"CREATE (?:UNIQUE )?INDEX (\w+) ON [^;]*")
DROP_TABLE_PATTERN = re.compile(r"DROP TABLE (\w+)")


def read_table_lines(sql: str) -> dict[str, set[str]]:
    """Map each table in CREATE TABLE statements to its column and constraint lines.

    Lines are compared as a set, because the order of the constraints does not matter.
    """
    tables = {}
    for table_name, body in CREATE_TABLE_PATTERN.findall(sql):
        lines = {line.strip().rstrip(",").strip() for line in body.splitlines()}
        tables[table_name] = lines - {""}
    return tables


def read_index_statements(sql: str) -> dict[str, str]:
    """Map each index in CREATE INDEX statements to the statement with single spaces."""
    return {
        match.group(1): " ".join(match.group(0).split())
        for match in CREATE_INDEX_PATTERN.finditer(sql)
    }


def compile_models_to_sql() -> str:
    """Return the CREATE TABLE and CREATE INDEX statements of every table class."""
    statements = []
    for table in Base.metadata.sorted_tables:
        statements.append(str(CreateTable(table).compile(dialect=POSTGRES_DIALECT)))
        for index in table.indexes:
            statements.append(str(CreateIndex(index).compile(dialect=POSTGRES_DIALECT)) + ";")
    return "\n".join(statements)


def render_migration_sql(monkeypatch: pytest.MonkeyPatch, *, upgrade: bool) -> str:
    """Return the SQL that 'alembic upgrade head' or 'alembic downgrade base' would run."""
    # Offline mode needs a URL only to pick the SQL dialect; nothing connects to it.
    monkeypatch.setattr(config, "DATABASE_URL", "postgresql+psycopg://test@localhost/test")
    output = io.StringIO()
    # No alembic.ini here: its logging section would replace the logging setup of pytest.
    alembic_config = Config(output_buffer=output)
    alembic_config.set_main_option("script_location", str(ALEMBIC_DIR))
    if upgrade:
        command.upgrade(alembic_config, "head", sql=True)
    else:
        command.downgrade(alembic_config, "head:base", sql=True)
    return output.getvalue()


def test_every_table_has_a_tenant_id():
    tables_without_tenant = [
        table.name for table in Base.metadata.sorted_tables if "tenant_id" not in table.columns
    ]

    assert tables_without_tenant == []


def test_every_key_and_index_starts_with_tenant_id():
    # Draft §1: tenant_id is the first column of every key and index the code queries by, and a
    # child points to its parent by (tenant_id, id).
    keys_with_another_first_column = []
    for table in Base.metadata.sorted_tables:
        keys = [
            constraint
            for constraint in table.constraints
            if isinstance(constraint, UniqueConstraint | ForeignKeyConstraint)
        ]
        for key in [*keys, *table.indexes]:
            first_column = next(iter(key.columns))
            if first_column.name != "tenant_id" and key.name not in KEYS_WITHOUT_TENANT_FIRST:
                keys_with_another_first_column.append(f"{table.name}: {key.name}")

    assert keys_with_another_first_column == []


def test_the_listed_exceptions_are_real_keys():
    # Guards the test above: the exceptions must exist, or they hide nothing and should go.
    key_names = {
        constraint.name
        for table in Base.metadata.sorted_tables
        for constraint in table.constraints
        if not isinstance(constraint, PrimaryKeyConstraint)
    }

    assert KEYS_WITHOUT_TENANT_FIRST <= key_names


def test_every_name_fits_the_postgres_limit():
    model_sql = compile_models_to_sql()
    names = re.findall(r"CONSTRAINT (\w+)", model_sql) + list(read_index_statements(model_sql))

    too_long = [name for name in names if len(name) > MAX_POSTGRES_NAME_LENGTH]

    assert too_long == []


def test_migration_creates_the_tables_exactly_as_the_models(monkeypatch):
    model_sql = compile_models_to_sql()
    migration_sql = render_migration_sql(monkeypatch, upgrade=True)

    migration_tables = read_table_lines(migration_sql)
    # Alembic's own table that remembers the applied revision.
    migration_tables.pop("alembic_version")

    assert migration_tables == read_table_lines(model_sql)


def test_migration_creates_the_indexes_exactly_as_the_models(monkeypatch):
    model_sql = compile_models_to_sql()
    migration_sql = render_migration_sql(monkeypatch, upgrade=True)

    assert read_index_statements(migration_sql) == read_index_statements(model_sql)


def test_migration_adds_the_local_tenant(monkeypatch):
    migration_sql = render_migration_sql(monkeypatch, upgrade=True)

    assert "INSERT INTO tenants (tenant_id, display_name) VALUES ('local', 'Local');" in (
        migration_sql
    )


def test_downgrade_drops_every_table_children_first(monkeypatch):
    migration_sql = render_migration_sql(monkeypatch, upgrade=False)

    dropped_tables = DROP_TABLE_PATTERN.findall(migration_sql)
    tables_parents_first = [table.name for table in Base.metadata.sorted_tables]

    assert dropped_tables == list(reversed(tables_parents_first))
