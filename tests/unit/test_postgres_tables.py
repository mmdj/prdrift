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
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateIndex, CreateTable

from prdrift import config
from prdrift.adapters.storage.postgres import Base, find_constraint_name
from tests.fakes import FakeDriverError

ALEMBIC_DIR = Path(__file__).parents[2] / "alembic"
# Postgres cuts longer names silently, so two long names could become one.
MAX_POSTGRES_NAME_LENGTH = 63
# Keys and indexes that do not start with tenant_id, on purpose (draft §2.2, §2.6, §2.11, §2.12).
KEYS_WITHOUT_TENANT_FIRST = {
    # A GitHub repository id is global: a webhook delivery finds the tenant through this key.
    "uq_repositories_host_external_id",
    # requirement_set_id already belongs to one tenant.
    "uq_requirements_requirement_set_id_req_id",
    # The age rules delete old rows of every tenant at once; no query reads rows by these.
    "ix_webhook_deliveries_received_at",
    "ix_check_cache_last_used_at",
}

POSTGRES_DIALECT = postgresql.dialect()
CREATE_TABLE_PATTERN = re.compile(r"CREATE TABLE (\w+) \((.*?)\n\)", re.DOTALL)
# An index that a later revision creates or drops, in the order the statements come.
INDEX_CHANGE_PATTERN = re.compile(r"CREATE (?:UNIQUE )?INDEX (\w+) ON [^;]*|DROP INDEX (\w+)")
DROP_TABLE_PATTERN = re.compile(r"DROP TABLE (\w+)")
# A later revision changes a table with these; they are applied in the order they come.
ALTER_TABLE_PATTERN = re.compile(
    r"ALTER TABLE (\w+) "
    r"(?:ADD (CONSTRAINT \w+ .*?)|DROP CONSTRAINT (\w+)|DROP COLUMN (\w+)"
    r"|ADD COLUMN (.*?)|ALTER COLUMN (\w+) SET NOT NULL"
    r"|ALTER COLUMN (\w+) TYPE (.*?));\n"
)


def read_table_lines(sql: str) -> dict[str, set[str]]:
    """Map each table to its column and constraint lines, after every later revision.

    Lines are compared as a set, because the order of the constraints does not matter. The
    statements are read in order, so a constraint that a later revision drops and adds again ends
    up as the later revision wrote it, and a dropped column is gone. A column added as nullable
    and then set NOT NULL ends up with the same line as in a CREATE TABLE. A new type replaces the
    old one in the column's line (one word, such as VECTOR(1024)). A dropped table is gone.
    """
    tables: dict[str, set[str]] = {}
    for table_name, body in CREATE_TABLE_PATTERN.findall(sql):
        lines = {line.strip().rstrip(",").strip() for line in body.splitlines()}
        tables[table_name] = lines - {""}
    for match in ALTER_TABLE_PATTERN.finditer(sql):
        (
            table_name,
            added_constraint,
            dropped_constraint,
            dropped_column,
            added_column,
            required_column,
            retyped_column,
            new_type,
        ) = match.groups()
        table_lines = tables[table_name]
        if added_constraint:
            table_lines.add(added_constraint)
        elif dropped_constraint:
            table_lines -= {
                line for line in table_lines if line.startswith(f"CONSTRAINT {dropped_constraint} ")
            }
        elif dropped_column:
            table_lines -= {line for line in table_lines if line.startswith(f"{dropped_column} ")}
        elif added_column:
            table_lines.add(added_column)
        elif retyped_column:
            column_line = next(
                line for line in table_lines if line.startswith(f"{retyped_column} ")
            )
            table_lines.remove(column_line)
            name, _old_type, *rest = column_line.split(" ")
            table_lines.add(" ".join([name, new_type, *rest]))
        else:
            column_line = next(
                line for line in table_lines if line.startswith(f"{required_column} ")
            )
            table_lines.remove(column_line)
            table_lines.add(f"{column_line} NOT NULL")
    # A table a later revision drops is gone (0015 dropped snapshot_sections).
    for dropped_table in DROP_TABLE_PATTERN.findall(sql):
        tables.pop(dropped_table, None)
    return tables


def read_index_statements(sql: str) -> dict[str, str]:
    """Map each index to its CREATE INDEX statement with single spaces; dropped ones are gone."""
    indexes: dict[str, str] = {}
    for match in INDEX_CHANGE_PATTERN.finditer(sql):
        created_name, dropped_name = match.groups()
        if dropped_name:
            indexes.pop(dropped_name)
        else:
            indexes[created_name] = " ".join(match.group(0).split())
    return indexes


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
    index_names = {index.name for table in Base.metadata.sorted_tables for index in table.indexes}

    assert KEYS_WITHOUT_TENANT_FIRST <= key_names | index_names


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
    # A table that a later revision dropped is created again on the way down, then dropped by the
    # revision that made it (snapshot_sections: 0015 down, then 0008 down).
    recreated_tables = {table_name for table_name, _ in CREATE_TABLE_PATTERN.findall(migration_sql)}

    assert sorted(dropped_tables) == sorted(set(Base.metadata.tables) | recreated_tables)
    # Every table goes before each table it points to; the order among others does not matter.
    position = {table_name: index for index, table_name in enumerate(dropped_tables)}
    parents_dropped_first = [
        f"{table.name} after {key.referred_table.name}"
        for table in Base.metadata.sorted_tables
        for key in table.foreign_key_constraints
        if position[table.name] > position[key.referred_table.name]
    ]
    assert parents_dropped_first == []


@pytest.mark.parametrize(
    ("constraint_name", "expected_name"),
    [
        ("uq_source_documents_name", "uq_source_documents_name"),
        (None, "unknown constraint"),
        # Another driver may put bytes or a number there; the error text needs a str.
        (b"uq_source_documents_name", "unknown constraint"),
    ],
)
def test_constraint_name_is_read_only_when_it_is_text(
    constraint_name: object, expected_name: str
) -> None:
    error = IntegrityError("INSERT ...", {}, FakeDriverError(constraint_name))

    assert find_constraint_name(error) == expected_name
