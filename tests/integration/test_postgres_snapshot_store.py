"""PostgresSnapshotStore and ingest_document on a real PostgreSQL.

Every test gets the connection fixture (tests/integration/conftest.py): the store works in
SAVEPOINTs inside the test's transaction, which is rolled back after the test.
"""

import json
import threading

import pytest
from sqlalchemy import Connection, delete, func, select
from sqlalchemy.exc import IntegrityError

from prdrift.adapters.documents.snapshot_readers import SNAPSHOT_READERS
from prdrift.adapters.storage.postgres import (
    PostgresSnapshotStore,
    RequirementRow,
    RequirementSetRow,
    SnapshotRow,
    SourceDocumentRow,
)
from prdrift.application.accounting import LOCAL_TENANT_ID, new_run_id
from prdrift.application.ingest_document import ingest_document
from prdrift.application.snapshot_store import ExtractionKey, RequirementSet
from prdrift.domain.models import Anchor, DocComment, Snapshot
from prdrift.domain.snapshot import compute_sha256
from tests.fakes import FakeLLMClient, make_requirement

PRD_TEXT = "# Discounts\n\n- Orders of 100 or more get a 10% discount.\n"
EXTRACTION_ANSWER = json.dumps(
    {
        "requirements": [
            {
                "text": "Orders of 100 or more get 10% off.",
                "quote": "Orders of 100 or more get a 10% discount.",
                "category": "functional",
            }
        ]
    }
)


def make_snapshot(markdown: str = "# Discounts\n", source_name: str = "prd.md") -> Snapshot:
    return Snapshot(
        source_kind="markdown",
        source_name=source_name,
        source_hash=compute_sha256(f"bytes of {markdown}".encode()),
        content_hash=compute_sha256(markdown.encode()),
        markdown=markdown,
        anchors=(
            Anchor(
                anchor_id="p-0000", paragraph_index=0, heading_path=("Discounts",), snapshot_line=1
            ),
        ),
        comments=(
            DocComment(comment_id="c1", author="Ann", text="Check this.", anchor_id="p-0000"),
        ),
    )


def make_requirement_set(snapshot: Snapshot, requirements=None) -> RequirementSet:
    if requirements is None:
        requirements = [
            make_requirement("REQ-001", quote="first"),
            make_requirement("REQ-002", quote="second", category="limit", critical=True),
        ]
    key = ExtractionKey(
        content_hash=snapshot.content_hash,
        prompt_version="v6",
        provider="ollama",
        model="gemma4:cloud",
    )
    return RequirementSet(key=key, requirements=requirements, extraction_run_id=new_run_id())


def count_rows(connection: Connection, row_class) -> int:
    return connection.scalar(select(func.count()).select_from(row_class))


def test_snapshot_and_requirements_come_back_as_they_were_saved(connection):
    store = PostgresSnapshotStore(connection)
    snapshot = make_snapshot()
    requirement_set = make_requirement_set(snapshot)

    store.save_ingest_result(LOCAL_TENANT_ID, snapshot, requirement_set)

    assert store.find_snapshot_by_source_hash(LOCAL_TENANT_ID, snapshot.source_hash) == snapshot
    loaded = store.load_requirements(LOCAL_TENANT_ID, requirement_set.key)
    assert loaded == requirement_set.requirements


def test_unknown_hash_and_unknown_key_give_none(connection):
    store = PostgresSnapshotStore(connection)
    snapshot = make_snapshot()

    assert store.find_snapshot_by_source_hash(LOCAL_TENANT_ID, snapshot.source_hash) is None
    assert store.load_requirements(LOCAL_TENANT_ID, make_requirement_set(snapshot).key) is None


def test_another_tenant_does_not_see_the_rows(connection):
    store = PostgresSnapshotStore(connection)
    snapshot = make_snapshot()
    requirement_set = make_requirement_set(snapshot)
    store.save_ingest_result(LOCAL_TENANT_ID, snapshot, requirement_set)

    assert store.find_snapshot_by_source_hash("other", snapshot.source_hash) is None
    assert store.load_requirements("other", requirement_set.key) is None


def test_failure_in_the_middle_of_a_save_leaves_no_row(connection):
    store = PostgresSnapshotStore(connection)
    snapshot = make_snapshot()
    # Phase 0 passes the pydantic model but not CHECK (phase >= 1): the second requirement is
    # refused after the document, the snapshot, the set and the first requirement were inserted.
    requirements = [
        make_requirement("REQ-001", quote="a"),
        make_requirement("REQ-002", quote="b", phase=0),
    ]

    with pytest.raises(IntegrityError, match="ck_requirements_phase_positive"):
        store.save_ingest_result(
            LOCAL_TENANT_ID, snapshot, make_requirement_set(snapshot, requirements)
        )

    assert count_rows(connection, SourceDocumentRow) == 0
    assert count_rows(connection, SnapshotRow) == 0
    assert count_rows(connection, RequirementSetRow) == 0
    assert count_rows(connection, RequirementRow) == 0


def test_new_version_of_a_file_is_the_next_version_of_the_same_document(connection):
    store = PostgresSnapshotStore(connection)
    first = make_snapshot("# Discounts\n")
    second = make_snapshot("# Discounts and caps\n")

    store.save_ingest_result(LOCAL_TENANT_ID, first, None)
    store.save_ingest_result(LOCAL_TENANT_ID, second, None)

    rows = connection.execute(
        select(SnapshotRow.source_document_id, SnapshotRow.version_number).order_by(SnapshotRow.id)
    ).all()
    assert [row.version_number for row in rows] == [1, 2]
    assert rows[0].source_document_id == rows[1].source_document_id
    assert count_rows(connection, SourceDocumentRow) == 1


def test_saving_a_stored_snapshot_adds_only_the_new_set(connection):
    store = PostgresSnapshotStore(connection)
    snapshot = make_snapshot()
    store.save_ingest_result(LOCAL_TENANT_ID, snapshot, None)

    store.save_ingest_result(LOCAL_TENANT_ID, snapshot, make_requirement_set(snapshot))

    assert count_rows(connection, SnapshotRow) == 1
    assert count_rows(connection, RequirementSetRow) == 1


def test_the_same_extraction_saved_twice_keeps_one_set(connection):
    # Two parallel ingests that both extracted: the second save adds nothing instead of failing.
    store = PostgresSnapshotStore(connection)
    snapshot = make_snapshot()

    first = store.save_ingest_result(LOCAL_TENANT_ID, snapshot, make_requirement_set(snapshot))
    second = store.save_ingest_result(LOCAL_TENANT_ID, snapshot, make_requirement_set(snapshot))

    assert count_rows(connection, RequirementSetRow) == 1
    assert count_rows(connection, RequirementRow) == 2
    # The second save returns the stored set, so both callers report the same ids.
    assert second == first


def test_requirement_set_keeps_the_extraction_run_id(connection):
    store = PostgresSnapshotStore(connection)
    snapshot = make_snapshot()
    requirement_set = make_requirement_set(snapshot)

    store.save_ingest_result(LOCAL_TENANT_ID, snapshot, requirement_set)

    stored_run_id = connection.scalar(select(RequirementSetRow.extraction_run_id))
    assert stored_run_id.hex == requirement_set.extraction_run_id


def test_repeated_ingest_of_the_same_file_makes_no_llm_call(connection, tmp_path):
    prd_path = tmp_path / "prd.md"
    prd_path.write_text(PRD_TEXT, encoding="utf-8")
    fake_client = FakeLLMClient(EXTRACTION_ANSWER, model="gemma4:cloud")
    store = PostgresSnapshotStore(connection)

    def ingest():
        return ingest_document(
            prd_path,
            fake_client,
            data_dir=tmp_path / "data",
            snapshot_store=store,
            snapshot_readers=SNAPSHOT_READERS,
            tenant_id=LOCAL_TENANT_ID,
            run_entries=[],
        )

    first = ingest()
    second = ingest()

    assert fake_client.call_count == 1
    assert not first.reused_snapshot
    assert not first.reused_requirements
    assert second.reused_snapshot
    assert second.reused_requirements
    assert second.requirements == first.requirements
    assert second.requirements[0].anchor_id == "p-0001"


def test_two_parallel_saves_of_a_new_file_store_one_snapshot(migrated_database, monkeypatch):
    # Real parallel transactions need committed rows, so this test uses the engine itself and
    # deletes its rows at the end: the other tests count rows and must not see them.
    snapshot = make_snapshot("# Race\n", source_name="race.md")
    both_looked = threading.Barrier(2)
    original_lock = PostgresSnapshotStore.lock_document_row

    def wait_then_lock(self, session, tenant_id, snapshot):
        # Both saves have looked for the snapshot and found none before either one locks.
        both_looked.wait(timeout=10)
        return original_lock(self, session, tenant_id, snapshot)

    monkeypatch.setattr(PostgresSnapshotStore, "lock_document_row", wait_then_lock)
    store = PostgresSnapshotStore(migrated_database)
    threads = [
        threading.Thread(target=store.save_ingest_result, args=(LOCAL_TENANT_ID, snapshot, None))
        for _ in range(2)
    ]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        with migrated_database.connect() as connection:
            stored_count = connection.scalar(
                select(func.count())
                .select_from(SnapshotRow)
                .where(SnapshotRow.source_hash == snapshot.source_hash)
            )
    finally:
        with migrated_database.begin() as connection:
            connection.execute(delete(SnapshotRow).where(SnapshotRow.source_name == "race.md"))
            connection.execute(delete(SourceDocumentRow).where(SourceDocumentRow.name == "race.md"))

    assert stored_count == 1


def save_version(store, markdown, quotes, source_name="prd.md"):
    """Save one version of a document whose extraction numbered its quotes REQ-001, REQ-002, ..."""
    snapshot = make_snapshot(markdown, source_name=source_name)
    requirements = [
        make_requirement(f"REQ-{number:03d}", quote=quote)
        for number, quote in enumerate(quotes, start=1)
    ]
    stored = store.save_ingest_result(
        LOCAL_TENANT_ID, snapshot, make_requirement_set(snapshot, requirements)
    )
    return [(requirement.req_id, requirement.quote) for requirement in stored]


def read_counter(connection, name="prd.md"):
    return connection.scalar(
        select(SourceDocumentRow.next_requirement_number).where(SourceDocumentRow.name == name)
    )


def test_new_version_keeps_ids_by_quote_and_numbers_new_ones_after_the_last(connection):
    store = PostgresSnapshotStore(connection)
    save_version(store, "# v1\n", ["a", "b"])

    second = save_version(store, "# v2\n", ["new rule", "a", "b"])

    assert second == [("REQ-003", "new rule"), ("REQ-001", "a"), ("REQ-002", "b")]
    assert read_counter(connection) == 4


def test_stored_set_has_the_carried_over_ids(connection):
    store = PostgresSnapshotStore(connection)
    save_version(store, "# v1\n", ["a", "b"])
    second_snapshot = make_snapshot("# v2\n")
    requirement_set = make_requirement_set(
        second_snapshot,
        [make_requirement("REQ-001", quote="b"), make_requirement("REQ-002", quote="c")],
    )

    returned = store.save_ingest_result(LOCAL_TENANT_ID, second_snapshot, requirement_set)
    loaded = store.load_requirements(LOCAL_TENANT_ID, requirement_set.key)

    assert [requirement.req_id for requirement in returned] == ["REQ-002", "REQ-003"]
    assert loaded == returned


def test_removed_requirement_number_is_never_given_again(connection):
    store = PostgresSnapshotStore(connection)
    save_version(store, "# v1\n", ["a", "b", "c"])
    save_version(store, "# v2\n", ["a", "c"])

    third = save_version(store, "# v3\n", ["a", "c", "d"])

    assert third == [("REQ-001", "a"), ("REQ-003", "c"), ("REQ-004", "d")]


def test_set_saved_without_a_counter_gets_new_numbers_after_its_highest(connection):
    # Sets saved before the counter was kept: REQ-001 to REQ-003 stored, the counter still at 1.
    store = PostgresSnapshotStore(connection)
    save_version(store, "# v1\n", ["a", "b", "c"])
    connection.execute(SourceDocumentRow.__table__.update().values(next_requirement_number=1))

    second = save_version(store, "# v2\n", ["a", "d"])

    assert second == [("REQ-001", "a"), ("REQ-004", "d")]
    assert read_counter(connection) == 5


def test_each_document_has_its_own_numbers(connection):
    store = PostgresSnapshotStore(connection)
    save_version(store, "# pricing v1\n", ["a", "b"], source_name="pricing.md")

    other = save_version(store, "# checkout v1\n", ["c"], source_name="checkout.md")

    assert other == [("REQ-001", "c")]


def test_two_parallel_new_versions_never_give_one_number_twice(migrated_database, monkeypatch):
    # Committed rows from two threads, so the engine itself and a clean-up at the end (see the
    # parallel snapshot test above).
    name = "parallel.md"
    store = PostgresSnapshotStore(migrated_database)
    both_ready = threading.Barrier(2)
    original_lock = PostgresSnapshotStore.lock_document_row

    def wait_then_lock(self, session, tenant_id, snapshot):
        both_ready.wait(timeout=10)
        return original_lock(self, session, tenant_id, snapshot)

    returned_ids = []

    def save_new_version(markdown, quote):
        snapshot = make_snapshot(markdown, source_name=name)
        requirement_set = make_requirement_set(snapshot, [make_requirement("REQ-001", quote=quote)])
        stored = store.save_ingest_result(LOCAL_TENANT_ID, snapshot, requirement_set)
        returned_ids.extend(requirement.req_id for requirement in stored)

    try:
        save_new_version("# v1\n", "a")
        monkeypatch.setattr(PostgresSnapshotStore, "lock_document_row", wait_then_lock)
        threads = [
            threading.Thread(target=save_new_version, args=("# v2 left\n", "left")),
            threading.Thread(target=save_new_version, args=("# v2 right\n", "right")),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
    finally:
        with migrated_database.begin() as connection:
            document_ids = select(SourceDocumentRow.id).where(SourceDocumentRow.name == name)
            set_ids = select(RequirementSetRow.id).where(
                RequirementSetRow.source_document_id.in_(document_ids)
            )
            connection.execute(
                delete(RequirementRow).where(RequirementRow.requirement_set_id.in_(set_ids))
            )
            connection.execute(
                delete(RequirementSetRow).where(
                    RequirementSetRow.source_document_id.in_(document_ids)
                )
            )
            connection.execute(delete(SnapshotRow).where(SnapshotRow.source_name == name))
            connection.execute(delete(SourceDocumentRow).where(SourceDocumentRow.name == name))

    assert returned_ids[0] == "REQ-001"
    assert sorted(returned_ids[1:]) == ["REQ-002", "REQ-003"]


def test_numbers_of_deleted_sets_are_not_given_again(connection):
    # Old sets deleted later (a retention clean-up): their rows are gone, the counter remembers.
    store = PostgresSnapshotStore(connection)
    save_version(store, "# v1\n", ["a", "b", "c"])
    connection.execute(delete(RequirementRow))
    connection.execute(delete(RequirementSetRow))

    second = save_version(store, "# v2\n", ["d"])

    assert second == [("REQ-004", "d")]
