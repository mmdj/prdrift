"""The first migration on a real PostgreSQL: upgrade, keys and checks at work, downgrade.

Needs an empty database named in PRDRIFT_TEST_DATABASE_URL, for example a second database in the
local container:
    docker exec prdrift-db createdb -U prdrift prdrift_test
    $env:PRDRIFT_TEST_DATABASE_URL = "postgresql+psycopg://prdrift:{password}@127.0.0.1:5432/prdrift_test"
Skipped when the variable is not set (as in CI). Every test ends with "alembic downgrade base",
which drops the tables, so the test refuses a database that already has tables.
"""

import hashlib
import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Engine, create_engine, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from prdrift import config
from prdrift.adapters.storage.postgres import (
    Base,
    RequirementRow,
    RequirementSetRow,
    SnapshotRow,
    SourceDocumentRow,
    TenantRow,
)

TEST_DATABASE_URL = os.environ.get("PRDRIFT_TEST_DATABASE_URL") or None
ALEMBIC_DIR = Path(__file__).parents[2] / "alembic"
SAMPLE_HASH = hashlib.sha256(b"sample").hexdigest()

pytestmark = pytest.mark.skipif(
    TEST_DATABASE_URL is None, reason="PRDRIFT_TEST_DATABASE_URL is not set"
)


def make_alembic_config() -> Config:
    """Return an Alembic config without alembic.ini, whose logging setup would replace pytest's."""
    alembic_config = Config()
    alembic_config.set_main_option("script_location", str(ALEMBIC_DIR))
    return alembic_config


@pytest.fixture
def database(monkeypatch) -> Iterator[Engine]:
    """Upgrade an empty test database to the newest revision, and downgrade it after the test."""
    # alembic/env.py reads the URL through config, so the test database replaces the real one.
    monkeypatch.setattr(config, "DATABASE_URL", TEST_DATABASE_URL)
    engine = create_engine(TEST_DATABASE_URL)
    # "alembic downgrade base" keeps Alembic's own table, empty, so a database left by an earlier
    # run still counts as empty.
    existing_tables = set(inspect(engine).get_table_names()) - {"alembic_version"}
    if existing_tables:
        pytest.fail(f"the test database must be empty, it has: {existing_tables}")

    command.upgrade(make_alembic_config(), "head")
    yield engine
    command.downgrade(make_alembic_config(), "base")
    engine.dispose()


def add_document(session: Session, tenant_id: str, name: str = "pricing") -> int:
    """Insert a document registered by name and return its id."""
    document = SourceDocumentRow(
        tenant_id=tenant_id, name=name, kind="markdown", created_at=datetime.now(UTC)
    )
    session.add(document)
    session.flush()
    return document.id


def make_snapshot(tenant_id: str, document_id: int, **changes: object) -> SnapshotRow:
    """Return version 1 of a document; changes replace single fields."""
    fields = {
        "tenant_id": tenant_id,
        "source_document_id": document_id,
        "version_number": 1,
        "source_kind": "markdown",
        "source_name": "pricing.md",
        "source_hash": SAMPLE_HASH,
        "content_hash": SAMPLE_HASH,
        "markdown": "# Pricing",
        "anchors": [],
        "comments": [],
        "created_at": datetime.now(UTC),
    }
    fields.update(changes)
    return SnapshotRow(**fields)


def add_requirement_set(session: Session) -> int:
    """Insert a document, its snapshot and one requirement set of tenant 'local'; return its id."""
    document_id = add_document(session, "local")
    snapshot = make_snapshot("local", document_id)
    session.add(snapshot)
    session.flush()
    requirement_set = RequirementSetRow(
        tenant_id="local",
        snapshot_id=snapshot.id,
        source_document_id=document_id,
        extraction_prompt_version="v3",
        provider="ollama",
        model="gemma4:cloud",
        created_at=datetime.now(UTC),
    )
    session.add(requirement_set)
    session.flush()
    return requirement_set.id


def make_requirement(requirement_set_id: int, **changes: object) -> RequirementRow:
    """Return a valid requirement of tenant 'local'; changes replace single fields."""
    fields = {
        "tenant_id": "local",
        "requirement_set_id": requirement_set_id,
        "req_id": "REQ-001",
        "quote_key": SAMPLE_HASH,
        "position": 1,
        "text": "A discount is at most 30%.",
        "quote": "Discounts never exceed 30%.",
        "category": "limit",
        "critical": True,
        "ambiguous": False,
    }
    fields.update(changes)
    return RequirementRow(**fields)


def test_upgrade_creates_the_tables_and_the_local_tenant(database):
    table_names = set(inspect(database).get_table_names())

    assert table_names == {*Base.metadata.tables, "alembic_version"}
    with Session(database) as session:
        assert session.scalars(select(TenantRow.display_name)).all() == ["Local"]


def test_database_after_upgrade_matches_the_models(database):
    # The same comparison that "alembic revision --autogenerate" makes: an empty list means a new
    # revision would have nothing to do.
    with database.connect() as connection:
        differences = compare_metadata(MigrationContext.configure(connection), Base.metadata)

    assert differences == []


def test_downgrade_removes_every_table(database):
    command.downgrade(make_alembic_config(), "base")

    assert inspect(database).get_table_names() == ["alembic_version"]
    # Put the tables back, so the fixture's own downgrade has something to remove.
    command.upgrade(make_alembic_config(), "head")


def test_a_snapshot_cannot_point_to_a_document_of_another_tenant(database):
    with Session(database) as session:
        session.add(TenantRow(tenant_id="other", display_name="Other"))
        document_id = add_document(session, "local")
        session.add(make_snapshot("other", document_id))

        with pytest.raises(IntegrityError, match="fk_snapshots_tenant_id_source_document_id"):
            session.flush()


def test_a_requirement_set_must_name_the_document_of_its_snapshot(database):
    with Session(database) as session:
        document_id = add_document(session, "local")
        other_document_id = add_document(session, "local", name="checkout")
        snapshot = make_snapshot("local", document_id)
        session.add(snapshot)
        session.flush()
        session.add(
            RequirementSetRow(
                tenant_id="local",
                snapshot_id=snapshot.id,
                source_document_id=other_document_id,
                extraction_prompt_version="v3",
                provider="ollama",
                model="gemma4:cloud",
                created_at=datetime.now(UTC),
            )
        )

        with pytest.raises(IntegrityError, match="fk_requirement_sets_snapshot"):
            session.flush()


@pytest.mark.parametrize("req_id", ["REQ-001", "REQ-999", "REQ-1000"])
def test_requirement_ids_with_three_or_more_digits_are_stored(database, req_id):
    with Session(database) as session:
        requirement_set_id = add_requirement_set(session)
        session.add(make_requirement(requirement_set_id, req_id=req_id))
        session.flush()


@pytest.mark.parametrize(
    ("field_name", "bad_value", "check_name"),
    [
        ("req_id", "REQ-12", "ck_requirements_req_id_format"),
        ("quote_key", "not-a-hash", "ck_requirements_quote_key_sha256"),
        ("category", "performance", "ck_requirements_category_known"),
        ("phase", 0, "ck_requirements_phase_positive"),
    ],
)
def test_a_requirement_breaking_a_check_is_refused(database, field_name, bad_value, check_name):
    with Session(database) as session:
        requirement_set_id = add_requirement_set(session)
        session.add(make_requirement(requirement_set_id, **{field_name: bad_value}))

        with pytest.raises(IntegrityError, match=check_name):
            session.flush()


def test_a_document_name_is_unique_per_tenant_outside_repositories(database):
    with Session(database) as session:
        session.add(TenantRow(tenant_id="other", display_name="Other"))
        add_document(session, "local")
        # The same name in another tenant is a different document.
        add_document(session, "other")

        with pytest.raises(IntegrityError, match="uq_source_documents_tenant_id_name"):
            add_document(session, "local")
