"""Keys and checks of docs/db_schema_draft.md §2.1-§2.6 at work on a real PostgreSQL.

Every test gets the session fixture (tests/integration/conftest.py): its rows are rolled back
after the test. A test expecting a refusal matches the constraint name, so it fails when the
row is refused for another reason. The unit test that the migration matches the models cannot
catch a constraint removed from both, these tests do.
"""

import hashlib
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from prdrift.adapters.storage.postgres import (
    RepositoryRow,
    RequirementDecisionRow,
    RequirementRow,
    RequirementSetRow,
    SnapshotRow,
    SourceDocumentRow,
    TenantRow,
)

SAMPLE_HASH = hashlib.sha256(b"sample").hexdigest()
# An id that no row has: every id column is numbered by Postgres, from 1.
MISSING_ID = 999_999


def add_other_tenant(session: Session) -> str:
    """Insert a second tenant next to the seed tenant 'local' and return its id."""
    session.add(TenantRow(tenant_id="other", display_name="Other"))
    session.flush()
    return "other"


def add_repository(session: Session, tenant_id: str = "local", external_id: int = 1) -> int:
    """Insert a GitHub repository and return its id."""
    repository = RepositoryRow(
        tenant_id=tenant_id,
        host="github",
        external_id=external_id,
        full_name="owner/shop",
        created_at=datetime.now(UTC),
    )
    session.add(repository)
    session.flush()
    return repository.id


def add_document(
    session: Session,
    tenant_id: str = "local",
    name: str = "pricing",
    repository_id: int | None = None,
) -> int:
    """Insert a document, by name or as a prd: file of a repository, and return its id."""
    document = SourceDocumentRow(
        tenant_id=tenant_id,
        name=name,
        kind="markdown",
        repository_id=repository_id,
        created_at=datetime.now(UTC),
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


def add_snapshot(session: Session, document_id: int, **changes: object) -> int:
    """Insert a snapshot of a document of tenant 'local' and return its id."""
    snapshot = make_snapshot("local", document_id, **changes)
    session.add(snapshot)
    session.flush()
    return snapshot.id


def make_requirement_set(
    snapshot_id: int, document_id: int, **changes: object
) -> RequirementSetRow:
    """Return a requirement set of tenant 'local'; changes replace single fields."""
    fields = {
        "tenant_id": "local",
        "snapshot_id": snapshot_id,
        "source_document_id": document_id,
        "extraction_prompt_version": "v3",
        "provider": "ollama",
        "model": "gemma4:cloud",
        "created_at": datetime.now(UTC),
    }
    fields.update(changes)
    return RequirementSetRow(**fields)


def add_requirement_set(session: Session) -> int:
    """Insert a document, its snapshot and one requirement set of tenant 'local'; return its id."""
    document_id = add_document(session)
    snapshot_id = add_snapshot(session, document_id)
    requirement_set = make_requirement_set(snapshot_id, document_id)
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


# Tenant isolation: a row can never point to a row of another tenant (draft §1).


def test_a_repository_needs_an_existing_tenant(session):
    with pytest.raises(IntegrityError, match="fk_repositories_tenant_id_tenants"):
        add_repository(session, "missing")


def test_a_document_registered_by_name_needs_an_existing_tenant(session):
    # repository_id is NULL, so the key through repositories is not checked: only the document's
    # own key to tenants refuses it.
    with pytest.raises(IntegrityError, match="fk_source_documents_tenant_id_tenants"):
        add_document(session, "missing")


def test_a_document_cannot_point_to_a_repository_of_another_tenant(session):
    other_tenant_id = add_other_tenant(session)
    repository_id = add_repository(session, "local")

    with pytest.raises(
        IntegrityError, match="fk_source_documents_tenant_id_repository_id_repositories"
    ):
        add_document(session, other_tenant_id, repository_id=repository_id)


def test_a_snapshot_cannot_point_to_a_document_of_another_tenant(session):
    other_tenant_id = add_other_tenant(session)
    document_id = add_document(session, "local")
    session.add(make_snapshot(other_tenant_id, document_id))

    with pytest.raises(IntegrityError, match="fk_snapshots_tenant_id_source_document_id"):
        session.flush()


def test_a_requirement_set_must_name_the_document_of_its_snapshot(session):
    document_id = add_document(session)
    other_document_id = add_document(session, name="checkout")
    snapshot_id = add_snapshot(session, document_id)
    session.add(make_requirement_set(snapshot_id, other_document_id))

    with pytest.raises(IntegrityError, match="fk_requirement_sets_snapshot"):
        session.flush()


def test_a_requirement_cannot_point_to_a_set_of_another_tenant(session):
    other_tenant_id = add_other_tenant(session)
    requirement_set_id = add_requirement_set(session)
    session.add(make_requirement(requirement_set_id, tenant_id=other_tenant_id))

    with pytest.raises(
        IntegrityError, match="fk_requirements_tenant_id_requirement_set_id_requirement_sets"
    ):
        session.flush()


def test_a_requirement_needs_an_existing_set(session):
    session.add(make_requirement(MISSING_ID))

    with pytest.raises(
        IntegrityError, match="fk_requirements_tenant_id_requirement_set_id_requirement_sets"
    ):
        session.flush()


# Checks: closed lists, hashes and formats.


@pytest.mark.parametrize("req_id", ["REQ-001", "REQ-999", "REQ-1000"])
def test_requirement_ids_with_three_or_more_digits_are_stored(session, req_id):
    requirement_set_id = add_requirement_set(session)
    session.add(make_requirement(requirement_set_id, req_id=req_id))
    session.flush()

    stored_ids = session.scalars(
        select(RequirementRow.req_id).where(RequirementRow.requirement_set_id == requirement_set_id)
    ).all()

    assert stored_ids == [req_id]


@pytest.mark.parametrize(
    ("field_name", "bad_value", "check_name"),
    [
        ("req_id", "REQ-12", "ck_requirements_req_id_format"),
        ("req_id", "req-001", "ck_requirements_req_id_format"),
        ("quote_key", "not-a-hash", "ck_requirements_quote_key_sha256"),
        ("category", "performance", "ck_requirements_category_known"),
        ("phase", 0, "ck_requirements_phase_positive"),
    ],
)
def test_a_requirement_breaking_a_check_is_refused(session, field_name, bad_value, check_name):
    requirement_set_id = add_requirement_set(session)
    session.add(make_requirement(requirement_set_id, **{field_name: bad_value}))

    with pytest.raises(IntegrityError, match=check_name):
        session.flush()


@pytest.mark.parametrize(
    ("field_name", "bad_value", "check_name"),
    [
        ("source_hash", "not-a-hash", "ck_snapshots_source_hash_sha256"),
        # The check wants lowercase hex, the form hashlib.hexdigest() gives.
        ("source_hash", SAMPLE_HASH.upper(), "ck_snapshots_source_hash_sha256"),
        ("content_hash", SAMPLE_HASH[:-1], "ck_snapshots_content_hash_sha256"),
        ("source_kind", "pdf", "ck_snapshots_source_kind_known"),
    ],
)
def test_a_snapshot_breaking_a_check_is_refused(session, field_name, bad_value, check_name):
    document_id = add_document(session)
    session.add(make_snapshot("local", document_id, **{field_name: bad_value}))

    with pytest.raises(IntegrityError, match=check_name):
        session.flush()


def test_a_document_of_an_unknown_kind_is_refused(session):
    session.add(
        SourceDocumentRow(
            tenant_id="local", name="pricing", kind="pdf", created_at=datetime.now(UTC)
        )
    )

    with pytest.raises(IntegrityError, match="ck_source_documents_kind_known"):
        session.flush()


def test_a_repository_on_an_unknown_host_is_refused(session):
    session.add(
        RepositoryRow(
            tenant_id="local",
            host="gitlab",
            external_id=1,
            full_name="owner/shop",
            created_at=datetime.now(UTC),
        )
    )

    with pytest.raises(IntegrityError, match="ck_repositories_host_known"):
        session.flush()


def make_decision(**changes: object) -> RequirementDecisionRow:
    """Return a valid decision on a new set of tenant 'local'; changes replace single fields."""
    fields: dict[str, object] = {
        "tenant_id": "local",
        "quote_key": SAMPLE_HASH,
        "content_hash": SAMPLE_HASH,
        "decision": "accepted",
        "requirement": {"req_id": "REQ-001", "text": "Rule.", "quote": "x", "category": "other"},
        "decided_by": "pm-alice",
        "decided_at": datetime.now(UTC),
        "decision_source": "cli",
    }
    fields.update(changes)
    return RequirementDecisionRow(**fields)


def add_decision(session: Session, **changes: object) -> None:
    """Insert one decision on a new document and set, then send it to the database."""
    set_id = add_requirement_set(session)
    set_row = session.get(RequirementSetRow, set_id)
    assert set_row is not None
    decision_fields = {
        "source_document_id": set_row.source_document_id,
        "requirement_set_id": set_id,
        **changes,
    }
    session.add(make_decision(**decision_fields))
    session.flush()


@pytest.mark.parametrize("decision", ["accepted", "not_a_requirement"])
def test_a_known_decision_is_stored(session, decision):
    add_decision(session, decision=decision)


@pytest.mark.parametrize(
    ("changes", "constraint"),
    [
        ({"decision": "maybe"}, "ck_requirement_decisions_decision_known"),
        ({"decision_source": "email"}, "ck_requirement_decisions_decision_source_known"),
        ({"quote_key": "not-a-hash"}, "ck_requirement_decisions_quote_key_sha256"),
        ({"content_hash": "not-a-hash"}, "ck_requirement_decisions_content_hash_sha256"),
    ],
    ids=["decision", "source", "quote key", "content hash"],
)
def test_a_decision_with_an_unknown_value_is_refused(session, changes, constraint):
    with pytest.raises(IntegrityError, match=constraint):
        add_decision(session, **changes)


@pytest.mark.parametrize("missing_column", ["decided_by", "decided_at", "requirement"])
def test_a_decision_without_its_author_time_or_content_is_refused(session, missing_column):
    with pytest.raises(IntegrityError, match="not-null"):
        add_decision(session, **{missing_column: None})


def test_a_decision_on_a_set_that_does_not_exist_is_refused(session):
    document_id = add_document(session)
    session.add(make_decision(source_document_id=document_id, requirement_set_id=MISSING_ID))

    with pytest.raises(IntegrityError, match="fk_requirement_decisions_set"):
        session.flush()


# Unique keys: one row per thing the code looks up.


def test_a_document_name_is_unique_per_tenant_outside_repositories(session):
    other_tenant_id = add_other_tenant(session)
    add_document(session, "local")
    # The same name in another tenant is a different document.
    add_document(session, other_tenant_id)

    with pytest.raises(IntegrityError, match="uq_source_documents_tenant_id_name"):
        add_document(session, "local")


def test_a_prd_file_name_is_unique_per_repository(session):
    repository_id = add_repository(session)
    add_document(session, name="docs/pricing.md", repository_id=repository_id)
    # The same name outside the repository is in the other index, so it is allowed.
    add_document(session, name="docs/pricing.md")

    with pytest.raises(IntegrityError, match="uq_source_documents_tenant_id_repository_id_name"):
        add_document(session, name="docs/pricing.md", repository_id=repository_id)


def test_a_repository_belongs_to_one_tenant_only(session):
    other_tenant_id = add_other_tenant(session)
    add_repository(session, "local", external_id=42)

    with pytest.raises(IntegrityError, match="uq_repositories_host_external_id"):
        add_repository(session, other_tenant_id, external_id=42)


def test_a_document_version_number_is_used_once(session):
    document_id = add_document(session)
    add_snapshot(session, document_id, version_number=1)

    with pytest.raises(
        IntegrityError, match="uq_snapshots_tenant_id_source_document_id_version_number"
    ):
        add_snapshot(session, document_id, version_number=1)


def test_a_snapshot_is_extracted_once_per_prompt_provider_and_model(session):
    document_id = add_document(session)
    snapshot_id = add_snapshot(session, document_id)
    session.add(make_requirement_set(snapshot_id, document_id))
    # Another model is another extraction result of the same snapshot.
    session.add(make_requirement_set(snapshot_id, document_id, model="qwen3:cloud"))
    session.flush()
    session.add(make_requirement_set(snapshot_id, document_id))

    with pytest.raises(IntegrityError, match="uq_requirement_sets_extraction_key"):
        session.flush()


def test_a_requirement_id_is_used_once_per_set(session):
    requirement_set_id = add_requirement_set(session)
    session.add(make_requirement(requirement_set_id, req_id="REQ-001", position=1))
    session.flush()
    session.add(make_requirement(requirement_set_id, req_id="REQ-001", position=2))

    with pytest.raises(IntegrityError, match="uq_requirements_requirement_set_id_req_id"):
        session.flush()


# The queries the keys and indexes are built for.


def test_the_latest_snapshot_and_its_requirements_in_document_order(session):
    document_id = add_document(session)
    add_snapshot(session, document_id, version_number=1, markdown="# Pricing v1")
    latest_snapshot_id = add_snapshot(
        session, document_id, version_number=2, markdown="# Pricing v2"
    )
    requirement_set = make_requirement_set(latest_snapshot_id, document_id)
    session.add(requirement_set)
    session.flush()
    # Display ids do not give the order: REQ-003 was added to the document above REQ-001.
    session.add(make_requirement(requirement_set.id, req_id="REQ-001", position=2))
    session.add(make_requirement(requirement_set.id, req_id="REQ-003", position=1))
    session.flush()

    latest_markdown = session.scalars(
        select(SnapshotRow.markdown)
        .where(SnapshotRow.tenant_id == "local", SnapshotRow.source_document_id == document_id)
        .order_by(SnapshotRow.version_number.desc())
        .limit(1)
    ).one()
    requirement_ids = session.scalars(
        select(RequirementRow.req_id)
        .where(
            RequirementRow.tenant_id == "local",
            RequirementRow.requirement_set_id == requirement_set.id,
        )
        .order_by(RequirementRow.position)
    ).all()

    assert latest_markdown == "# Pricing v2"
    assert requirement_ids == ["REQ-003", "REQ-001"]
