"""PostgresSnapshotStore and ingest_document on a real PostgreSQL.

Every test gets the connection fixture (tests/integration/conftest.py): the store works in
SAVEPOINTs inside the test's transaction, which is rolled back after the test.
"""

import json
import logging
import threading
import time
from typing import Any

import pytest
from sqlalchemy import Connection, delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError, NoResultFound

from prdrift.adapters.documents.snapshot_readers import SNAPSHOT_READERS
from prdrift.adapters.storage.postgres import (
    Base,
    PostgresSnapshotStore,
    RepositoryRow,
    RequirementDecisionRow,
    RequirementRow,
    RequirementSetRow,
    SnapshotRow,
    SourceDocumentRow,
    TenantRow,
)
from prdrift.adapters.storage.pull_request_locks import (
    InProcessPullRequestLock,
    PostgresPullRequestLock,
)
from prdrift.application.accounting import (
    LEDGER_FILE_NAME,
    LOCAL_TENANT_ID,
    JsonLinesLedger,
    new_run_id,
)
from prdrift.application.ingest_document import ingest_document
from prdrift.application.llm_client import LLMAnswer
from prdrift.application.snapshot_store import (
    DocumentKey,
    ExtractionKey,
    RepositoryKey,
    RequirementSet,
)
from prdrift.domain.models import Anchor, DocComment, RequirementDecision, Snapshot
from prdrift.domain.snapshot import compute_sha256
from tests.fakes import FakeDriverError, FakeLLMClient, make_requirement

PRD_TEXT = "# Discounts\n\n- Orders of 100 or more get a 10% discount.\n"
DOCUMENT = DocumentKey(name="prd.md")
SHOP_REPOSITORY = RepositoryKey(host="github", external_id=1296269, full_name="octo-org/shop")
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


def make_requirement_set(
    snapshot: Snapshot, requirements=None, model: str = "gemma4:cloud"
) -> RequirementSet:
    if requirements is None:
        requirements = [
            make_requirement("REQ-001", quote="first"),
            make_requirement("REQ-002", quote="second", category="limit", critical=True),
        ]
    key = ExtractionKey(
        content_hash=snapshot.content_hash,
        prompt_version="v6",
        provider="ollama",
        model=model,
    )
    return RequirementSet(key=key, requirements=requirements, extraction_run_id=new_run_id())


def count_rows(connection: Connection, row_class: type[Base]) -> int:
    return connection.execute(select(func.count()).select_from(row_class)).scalar_one()


def test_snapshot_and_requirements_come_back_as_they_were_saved(connection):
    store = PostgresSnapshotStore(connection)
    snapshot = make_snapshot()
    requirement_set = make_requirement_set(snapshot)

    store.save_ingest_result(LOCAL_TENANT_ID, DOCUMENT, snapshot, requirement_set)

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
    store.save_ingest_result(LOCAL_TENANT_ID, DOCUMENT, snapshot, requirement_set)

    assert store.find_snapshot_by_source_hash("other", snapshot.source_hash) is None
    assert store.load_requirements("other", requirement_set.key) is None


def test_failure_in_the_middle_of_a_save_leaves_no_row(connection):
    store = PostgresSnapshotStore(connection)
    snapshot = make_snapshot()
    # model_copy() skips the pydantic checks, so phase 0 gets as far as CHECK (phase >= 1): the
    # second requirement is refused after the document, the snapshot, the set and the first
    # requirement were inserted.
    requirements = [
        make_requirement("REQ-001", quote="a"),
        make_requirement("REQ-002", quote="b").model_copy(update={"phase": 0}),
    ]

    with pytest.raises(IntegrityError, match="ck_requirements_phase_positive"):
        store.save_ingest_result(
            LOCAL_TENANT_ID, DOCUMENT, snapshot, make_requirement_set(snapshot, requirements)
        )

    assert count_rows(connection, SourceDocumentRow) == 0
    assert count_rows(connection, SnapshotRow) == 0
    assert count_rows(connection, RequirementSetRow) == 0
    assert count_rows(connection, RequirementRow) == 0


def test_new_version_of_a_file_is_the_next_version_of_the_same_document(connection):
    store = PostgresSnapshotStore(connection)
    first = make_snapshot("# Discounts\n")
    second = make_snapshot("# Discounts and caps\n")

    store.save_ingest_result(LOCAL_TENANT_ID, DOCUMENT, first, make_requirement_set(first))
    store.save_ingest_result(LOCAL_TENANT_ID, DOCUMENT, second, make_requirement_set(second))

    rows = connection.execute(
        select(SnapshotRow.source_document_id, SnapshotRow.version_number).order_by(SnapshotRow.id)
    ).all()
    assert [row.version_number for row in rows] == [1, 2]
    assert rows[0].source_document_id == rows[1].source_document_id
    assert count_rows(connection, SourceDocumentRow) == 1


def test_saving_a_stored_snapshot_adds_only_the_new_set(connection):
    store = PostgresSnapshotStore(connection)
    snapshot = make_snapshot()
    store.save_ingest_result(LOCAL_TENANT_ID, DOCUMENT, snapshot, make_requirement_set(snapshot))

    # Another model: a new extraction of the same snapshot.
    other_set = make_requirement_set(snapshot, model="gpt-oss:20b")
    store.save_ingest_result(LOCAL_TENANT_ID, DOCUMENT, snapshot, other_set)

    assert count_rows(connection, SnapshotRow) == 1
    assert count_rows(connection, RequirementSetRow) == 2


def test_the_same_extraction_saved_twice_keeps_one_set(connection):
    # Two parallel ingests that both extracted: the second save adds nothing instead of failing.
    store = PostgresSnapshotStore(connection)
    snapshot = make_snapshot()

    first = store.save_ingest_result(
        LOCAL_TENANT_ID, DOCUMENT, snapshot, make_requirement_set(snapshot)
    )
    second = store.save_ingest_result(
        LOCAL_TENANT_ID, DOCUMENT, snapshot, make_requirement_set(snapshot)
    )

    assert count_rows(connection, RequirementSetRow) == 1
    assert count_rows(connection, RequirementRow) == 2
    # The second save returns the stored set, so both callers report the same ids.
    assert second == first


def test_requirement_set_keeps_the_extraction_run_id(connection):
    store = PostgresSnapshotStore(connection)
    snapshot = make_snapshot()
    requirement_set = make_requirement_set(snapshot)

    store.save_ingest_result(LOCAL_TENANT_ID, DOCUMENT, snapshot, requirement_set)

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
            ledger=JsonLinesLedger(tmp_path / "data" / LEDGER_FILE_NAME),
            document=DOCUMENT,
            snapshot_store=store,
            snapshot_readers=SNAPSHOT_READERS,
            tenant_id=LOCAL_TENANT_ID,
            run_entries=[],
            ingest_lock=InProcessPullRequestLock(),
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


def test_a_paid_extraction_with_phase_zero_is_stored_as_phase_one(connection, tmp_path):
    # The table has CHECK (phase >= 1): without the correction the paid answer would be lost.
    prd_path = tmp_path / "prd.md"
    prd_path.write_text(PRD_TEXT, encoding="utf-8")
    answer = json.loads(EXTRACTION_ANSWER)
    answer["requirements"][0]["phase"] = 0

    ingest_document(
        prd_path,
        FakeLLMClient(json.dumps(answer), model="gemma4:cloud"),
        ledger=JsonLinesLedger(tmp_path / "data" / LEDGER_FILE_NAME),
        document=DOCUMENT,
        snapshot_store=PostgresSnapshotStore(connection),
        snapshot_readers=SNAPSHOT_READERS,
        tenant_id=LOCAL_TENANT_ID,
        run_entries=[],
        ingest_lock=InProcessPullRequestLock(),
    )

    assert connection.scalars(select(RequirementRow.phase)).all() == [1]


def delete_document_rows(migrated_database, name):
    """Delete the committed rows of one document, children first."""
    with migrated_database.begin() as connection:
        document_ids = select(SourceDocumentRow.id).where(SourceDocumentRow.name == name)
        set_ids = select(RequirementSetRow.id).where(
            RequirementSetRow.source_document_id.in_(document_ids)
        )
        connection.execute(
            delete(RequirementRow).where(RequirementRow.requirement_set_id.in_(set_ids))
        )
        connection.execute(
            delete(RequirementSetRow).where(RequirementSetRow.source_document_id.in_(document_ids))
        )
        connection.execute(
            delete(SnapshotRow).where(SnapshotRow.source_document_id.in_(document_ids))
        )
        connection.execute(delete(SourceDocumentRow).where(SourceDocumentRow.name == name))


def test_two_parallel_saves_of_a_new_file_store_one_snapshot(migrated_database, monkeypatch):
    # Real parallel transactions need committed rows, so this test uses the engine itself and
    # deletes its rows at the end: the other tests count rows and must not see them.
    snapshot = make_snapshot("# Race\n", source_name="race.md")
    both_looked = threading.Barrier(2)
    original_lock = PostgresSnapshotStore.lock_document_row

    def wait_then_lock(self, session, tenant_id, document, snapshot):
        # Both saves have looked for the snapshot and found none before either one locks.
        both_looked.wait(timeout=10)
        return original_lock(self, session, tenant_id, document, snapshot)

    monkeypatch.setattr(PostgresSnapshotStore, "lock_document_row", wait_then_lock)
    store = PostgresSnapshotStore(migrated_database)
    document = DocumentKey(name="race.md")
    arguments = (LOCAL_TENANT_ID, document, snapshot, make_requirement_set(snapshot))
    threads = [threading.Thread(target=store.save_ingest_result, args=arguments) for _ in range(2)]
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
        delete_document_rows(migrated_database, "race.md")

    assert stored_count == 1


def save_version(store, markdown, quotes, document=DOCUMENT, tenant_id=LOCAL_TENANT_ID):
    """Save one version of a document whose extraction numbered its quotes REQ-001, REQ-002, ..."""
    snapshot = make_snapshot(markdown)
    requirements = [
        make_requirement(f"REQ-{number:03d}", quote=quote)
        for number, quote in enumerate(quotes, start=1)
    ]
    stored = store.save_ingest_result(
        tenant_id, document, snapshot, make_requirement_set(snapshot, requirements)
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

    returned = store.save_ingest_result(LOCAL_TENANT_ID, DOCUMENT, second_snapshot, requirement_set)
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
    connection.execute(update(SourceDocumentRow).values(next_requirement_number=1))

    second = save_version(store, "# v2\n", ["a", "d"])

    assert second == [("REQ-001", "a"), ("REQ-004", "d")]
    assert read_counter(connection) == 5


def test_each_document_has_its_own_numbers(connection):
    store = PostgresSnapshotStore(connection)
    save_version(store, "# pricing v1\n", ["a", "b"], document=DocumentKey(name="pricing"))

    other = save_version(store, "# checkout v1\n", ["c"], document=DocumentKey(name="checkout"))

    assert other == [("REQ-001", "c")]


def test_two_parallel_new_versions_never_give_one_number_twice(migrated_database, monkeypatch):
    # Committed rows from two threads, so the engine itself and a clean-up at the end (see the
    # parallel snapshot test above).
    name = "parallel.md"
    store = PostgresSnapshotStore(migrated_database)
    both_ready = threading.Barrier(2)
    original_lock = PostgresSnapshotStore.lock_document_row

    def wait_then_lock(self, session, tenant_id, document, snapshot):
        both_ready.wait(timeout=10)
        return original_lock(self, session, tenant_id, document, snapshot)

    returned_ids: list[str] = []

    def save_new_version(markdown, quote):
        snapshot = make_snapshot(markdown, source_name=name)
        requirement_set = make_requirement_set(snapshot, [make_requirement("REQ-001", quote=quote)])
        stored = store.save_ingest_result(
            LOCAL_TENANT_ID, DocumentKey(name=name), snapshot, requirement_set
        )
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
        delete_document_rows(migrated_database, name)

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


def add_other_tenant(connection: Connection) -> str:
    connection.execute(insert(TenantRow).values(tenant_id="other", display_name="Other"))
    return "other"


def read_document_names(connection: Connection) -> list[tuple[str, int | None]]:
    query = select(SourceDocumentRow.name, SourceDocumentRow.repository_id).order_by(
        SourceDocumentRow.id
    )
    return [(row.name, row.repository_id) for row in connection.execute(query)]


def load_newest(store, name, tenant_id=LOCAL_TENANT_ID):
    """Return the newest set of the document registered under the name, or None."""
    review_state = store.load_document_review(tenant_id, DocumentKey(name=name))
    if review_state is None:
        return None
    return review_state.newest


def test_registered_name_gives_its_last_stored_set(connection):
    store = PostgresSnapshotStore(connection)
    pricing = DocumentKey(name="pricing")
    save_version(store, "# v1\n", ["a"], document=pricing)
    save_version(store, "# v2\n", ["b", "a"], document=pricing)

    registered = load_newest(store, "pricing", LOCAL_TENANT_ID)

    assert registered.snapshot.markdown == "# v2\n"
    assert [(item.req_id, item.quote) for item in registered.requirements] == [
        ("REQ-002", "b"),
        ("REQ-001", "a"),
    ]


def test_unknown_name_gives_none(connection):
    store = PostgresSnapshotStore(connection)
    save_version(store, "# v1\n", ["a"], document=DocumentKey(name="pricing"))

    assert load_newest(store, "checkout", LOCAL_TENANT_ID) is None


def test_prd_file_of_a_repository_is_not_found_by_name(connection):
    # A config names registered documents only; a prd: path of some repository is not one.
    store = PostgresSnapshotStore(connection)
    file_document = DocumentKey(name="docs/pricing.md", repository=SHOP_REPOSITORY)
    save_version(store, "# v1\n", ["a"], document=file_document)

    assert load_newest(store, "docs/pricing.md", LOCAL_TENANT_ID) is None


def test_same_name_in_another_tenant_is_another_document(connection):
    store = PostgresSnapshotStore(connection)
    other_tenant_id = add_other_tenant(connection)
    pricing = DocumentKey(name="pricing")
    save_version(store, "# local pricing\n", ["a"], document=pricing)
    save_version(
        store, "# other pricing\n", ["b", "c"], document=pricing, tenant_id=other_tenant_id
    )

    local_document = load_newest(store, "pricing", LOCAL_TENANT_ID)
    other_document = load_newest(store, "pricing", other_tenant_id)

    assert local_document.snapshot.markdown == "# local pricing\n"
    assert [item.quote for item in local_document.requirements] == ["a"]
    assert other_document.snapshot.markdown == "# other pricing\n"
    # Numbered on its own: the other tenant's document did not continue the local counter.
    assert [item.req_id for item in other_document.requirements] == ["REQ-001", "REQ-002"]
    assert count_rows(connection, SourceDocumentRow) == 2


def test_same_file_name_in_two_folders_gives_two_documents(connection):
    store = PostgresSnapshotStore(connection)
    first = DocumentKey(name="docs/a/pricing.md", repository=SHOP_REPOSITORY)
    second = DocumentKey(name="docs/b/pricing.md", repository=SHOP_REPOSITORY)

    save_version(store, "# a\n", ["a"], document=first)
    second_ids = save_version(store, "# b\n", ["b"], document=second)

    repository_id = connection.scalar(select(RepositoryRow.id))
    assert read_document_names(connection) == [
        ("docs/a/pricing.md", repository_id),
        ("docs/b/pricing.md", repository_id),
    ]
    # Its own numbers: nothing was mixed into the first document.
    assert second_ids == [("REQ-001", "b")]


def test_same_path_in_two_repositories_gives_two_documents(connection):
    store = PostgresSnapshotStore(connection)
    other_repository = RepositoryKey(host="github", external_id=42, full_name="octo-org/admin")

    save_version(
        store,
        "# shop\n",
        ["a"],
        document=DocumentKey(name="docs/prd.md", repository=SHOP_REPOSITORY),
    )
    save_version(
        store,
        "# admin\n",
        ["b"],
        document=DocumentKey(name="docs/prd.md", repository=other_repository),
    )

    assert count_rows(connection, RepositoryRow) == 2
    assert count_rows(connection, SourceDocumentRow) == 2


def test_renamed_repository_keeps_its_row_and_gets_the_new_name(connection):
    store = PostgresSnapshotStore(connection)
    document = DocumentKey(name="docs/prd.md", repository=SHOP_REPOSITORY)
    renamed = SHOP_REPOSITORY.model_copy(update={"full_name": "octo-org/store"})

    save_version(store, "# v1\n", ["a"], document=document)
    save_version(
        store, "# v2\n", ["a"], document=document.model_copy(update={"repository": renamed})
    )

    assert connection.scalar(select(RepositoryRow.full_name)) == "octo-org/store"
    assert count_rows(connection, SourceDocumentRow) == 1


def test_repository_of_another_tenant_is_refused_and_left_as_it_was(connection):
    store = PostgresSnapshotStore(connection)
    other_tenant_id = add_other_tenant(connection)
    document = DocumentKey(name="docs/prd.md", repository=SHOP_REPOSITORY)
    save_version(store, "# v1\n", ["a"], document=document, tenant_id=other_tenant_id)
    # The same GitHub repository under another name: an update would be visible.
    renamed = SHOP_REPOSITORY.model_copy(update={"full_name": "octo-org/renamed"})
    renamed_document = document.model_copy(update={"repository": renamed})

    with pytest.raises(ValueError, match="octo-org/renamed belongs to another tenant"):
        save_version(store, "# v1\n", ["a"], document=renamed_document)

    query = select(RepositoryRow.tenant_id, RepositoryRow.full_name)
    other_tenant_row = connection.execute(query).one()
    assert (other_tenant_row.tenant_id, other_tenant_row.full_name) == ("other", "octo-org/shop")


def test_older_version_uploaded_again_becomes_the_current_version(connection):
    # The PRD was reverted: its old bytes again are a new version, so a PR check reads the old
    # text, not the one it replaced.
    store = PostgresSnapshotStore(connection)
    pricing = DocumentKey(name="pricing")
    save_version(store, "# v1\n", ["a"], document=pricing)
    save_version(store, "# v2\n", ["b"], document=pricing)

    save_version(store, "# v1\n", ["a"], document=pricing)

    registered = load_newest(store, "pricing", LOCAL_TENANT_ID)
    assert registered.snapshot.markdown == "# v1\n"
    assert [item.quote for item in registered.requirements] == ["a"]
    version_numbers = connection.scalars(
        select(SnapshotRow.version_number).order_by(SnapshotRow.version_number)
    ).all()
    assert version_numbers == [1, 2, 3]


def test_the_same_file_again_adds_no_version(connection):
    store = PostgresSnapshotStore(connection)
    pricing = DocumentKey(name="pricing")
    save_version(store, "# v1\n", ["a"], document=pricing)

    save_version(store, "# v1\n", ["a"], document=pricing)

    assert count_rows(connection, SnapshotRow) == 1
    assert count_rows(connection, RequirementSetRow) == 1


def test_copy_under_a_new_name_gets_its_own_rows_and_carries_its_ids(connection, tmp_path):
    # A copy of a stored file under a new name: no new extraction for the copy, but its own
    # snapshot row and set, so its next version carries the ids over from the copy.
    store = PostgresSnapshotStore(connection)
    original_path = tmp_path / "prd_discount.md"
    original_path.write_text(PRD_TEXT, encoding="utf-8")
    copy_path = tmp_path / "carry_demo.md"
    copy_path.write_text(PRD_TEXT, encoding="utf-8")

    def ingest(path, llm_client, name):
        return ingest_document(
            path,
            llm_client,
            ledger=JsonLinesLedger(tmp_path / "data" / LEDGER_FILE_NAME),
            document=DocumentKey(name=name),
            snapshot_store=store,
            snapshot_readers=SNAPSHOT_READERS,
            tenant_id=LOCAL_TENANT_ID,
            run_entries=[],
            ingest_lock=InProcessPullRequestLock(),
        )

    first_client = FakeLLMClient(EXTRACTION_ANSWER, model="gemma4:cloud")
    ingest(original_path, first_client, "discounts")
    copy_result = ingest(copy_path, first_client, "carry-demo")

    assert first_client.call_count == 1
    assert copy_result.reused_snapshot
    assert copy_result.reused_requirements
    copy_document = load_newest(store, "carry-demo", LOCAL_TENANT_ID)
    assert copy_document.snapshot.source_name == "carry_demo.md"
    assert count_rows(connection, SnapshotRow) == 2
    assert count_rows(connection, RequirementSetRow) == 2
    # Copied without a call: no ledger run to point to.
    copy_run_ids = connection.scalars(
        select(RequirementSetRow.extraction_run_id).order_by(RequirementSetRow.id)
    ).all()
    assert copy_run_ids[0] is not None
    assert copy_run_ids[1] is None

    # The changed copy: the extraction numbers the new rule first.
    copy_path.write_text(PRD_TEXT + "- Staff get no discount.\n", encoding="utf-8")
    changed_answer = json.dumps(
        {
            "requirements": [
                {
                    "text": "Staff get no discount.",
                    "quote": "Staff get no discount.",
                    "category": "functional",
                },
                {
                    "text": "Orders of 100 or more get 10% off.",
                    "quote": "Orders of 100 or more get a 10% discount.",
                    "category": "functional",
                },
            ]
        }
    )
    second_client = FakeLLMClient(changed_answer, model="gemma4:cloud")
    changed = ingest(copy_path, second_client, "carry-demo")

    assert second_client.call_count == 1
    assert [(item.req_id, item.quote) for item in changed.requirements] == [
        ("REQ-002", "Staff get no discount."),
        ("REQ-001", "Orders of 100 or more get a 10% discount."),
    ]


def test_reused_set_gets_its_anchors_computed_again(connection, tmp_path):
    # The document already has this set: its stored anchors are from the day it was saved, and a
    # fix in the anchor rule must still reach them without a new LLM call.
    prd_path = tmp_path / "prd.md"
    prd_path.write_text(PRD_TEXT, encoding="utf-8")
    fake_client = FakeLLMClient(EXTRACTION_ANSWER, model="gemma4:cloud")
    store = PostgresSnapshotStore(connection)

    def ingest():
        return ingest_document(
            prd_path,
            fake_client,
            ledger=JsonLinesLedger(tmp_path / "data" / LEDGER_FILE_NAME),
            document=DOCUMENT,
            snapshot_store=store,
            snapshot_readers=SNAPSHOT_READERS,
            tenant_id=LOCAL_TENANT_ID,
            run_entries=[],
            ingest_lock=InProcessPullRequestLock(),
        )

    ingest()
    connection.execute(update(RequirementRow).values(anchor_id="p-9999"))

    second = ingest()

    assert fake_client.call_count == 1
    assert [requirement.anchor_id for requirement in second.requirements] == ["p-0001"]


# Decisions on requirements (PRD F-04, ADR-0018).


def decide(
    store, name, req_ids, decision="accepted", decided_by="pm-bob", tenant_id=LOCAL_TENANT_ID
):
    """Store a decision on these requirements of the newest set of a registered document."""
    newest = load_newest(store, name, tenant_id)
    decisions = [
        RequirementDecision(requirement=requirement, decision=decision)
        for requirement in newest.requirements
        if requirement.req_id in req_ids
    ]
    store.save_requirement_decisions(tenant_id, newest.set_id, decisions, decided_by, "cli")


def load_decisions(store, name):
    review_state = store.load_document_review(LOCAL_TENANT_ID, DocumentKey(name=name))
    return [(item.requirement.req_id, item.decision) for item in review_state.decisions]


def test_a_new_document_has_no_decision(connection):
    store = PostgresSnapshotStore(connection)
    save_version(store, "# v1\n", ["a"], document=DocumentKey(name="pricing"))

    review_state = store.load_document_review(LOCAL_TENANT_ID, DocumentKey(name="pricing"))

    assert review_state is not None
    assert review_state.newest.version_number == 1
    assert review_state.decisions == []


def test_decisions_are_kept_in_order_and_with_their_author(connection):
    store = PostgresSnapshotStore(connection)
    save_version(store, "# v1\n", ["a", "b"], document=DocumentKey(name="pricing"))

    decide(store, "pricing", ["REQ-001"])
    decide(store, "pricing", ["REQ-002"], decision="not_a_requirement", decided_by="pm-carol")

    assert load_decisions(store, "pricing") == [
        ("REQ-001", "accepted"),
        ("REQ-002", "not_a_requirement"),
    ]
    authors = connection.scalars(
        select(RequirementDecisionRow.decided_by).order_by(RequirementDecisionRow.id)
    ).all()
    assert authors == ["pm-bob", "pm-carol"]


def test_a_changed_mind_adds_a_row_and_keeps_the_old_one(connection):
    # INSERT only: the audit keeps every decision; the latest one counts (ADR-0018).
    store = PostgresSnapshotStore(connection)
    save_version(store, "# v1\n", ["a"], document=DocumentKey(name="pricing"))

    decide(store, "pricing", ["REQ-001"], decision="not_a_requirement")
    decide(store, "pricing", ["REQ-001"])

    assert load_decisions(store, "pricing") == [
        ("REQ-001", "not_a_requirement"),
        ("REQ-001", "accepted"),
    ]


def test_decisions_of_one_document_stay_with_it(connection):
    store = PostgresSnapshotStore(connection)
    save_version(store, "# pricing\n", ["a"], document=DocumentKey(name="pricing"))
    save_version(store, "# checkout\n", ["a"], document=DocumentKey(name="checkout"))

    decide(store, "pricing", ["REQ-001"])

    assert load_decisions(store, "checkout") == []


def test_ids_come_from_the_accepted_requirements_first_then_from_the_last_stored(connection):
    # The owner's case: v1 a, b accepted; v2 a, c not decided; v3 a, b, c. b keeps the number
    # people accepted, c the number it got in v2.
    store = PostgresSnapshotStore(connection)
    pricing = DocumentKey(name="pricing")
    assert save_version(store, "# v1\n", ["a", "b"], document=pricing) == [
        ("REQ-001", "a"),
        ("REQ-002", "b"),
    ]
    decide(store, "pricing", ["REQ-001", "REQ-002"])
    assert save_version(store, "# v2\n", ["a", "c"], document=pricing) == [
        ("REQ-001", "a"),
        ("REQ-003", "c"),
    ]

    third = save_version(store, "# v3\n", ["a", "b", "c"], document=pricing)

    assert third == [("REQ-001", "a"), ("REQ-002", "b"), ("REQ-003", "c")]


def test_prd_file_review_is_found_by_repository_and_path(connection):
    store = PostgresSnapshotStore(connection)
    file_document = DocumentKey(name="docs/pricing.md", repository=SHOP_REPOSITORY)
    other_repository = RepositoryKey(host="github", external_id=42, full_name="octo-org/admin")
    save_version(store, "# v1\n", ["a"], document=file_document)

    found = store.load_document_review(LOCAL_TENANT_ID, file_document)
    in_other_repository = store.load_document_review(
        LOCAL_TENANT_ID, file_document.model_copy(update={"repository": other_repository})
    )

    assert found is not None
    assert [item.quote for item in found.newest.requirements] == ["a"]
    assert in_other_repository is None


def test_a_decision_on_a_set_of_another_tenant_is_refused(connection):
    store = PostgresSnapshotStore(connection)
    other_tenant_id = add_other_tenant(connection)
    save_version(store, "# v1\n", ["a"], document=DocumentKey(name="pricing"))
    newest = load_newest(store, "pricing")
    decision = RequirementDecision(requirement=newest.requirements[0], decision="accepted")

    with pytest.raises(NoResultFound):
        store.save_requirement_decisions(
            other_tenant_id, newest.set_id, [decision], "intruder", "pr_command"
        )

    assert load_decisions(store, "pricing") == []


def test_two_decisions_at_once_are_both_kept(migrated_database):
    # Committed rows from two threads, so the engine itself and a clean-up at the end (see the
    # parallel snapshot test above). Nothing is lost; the later row counts.
    name = "decision-race"
    store = PostgresSnapshotStore(migrated_database)
    save_version(store, "# v1\n", ["a"], document=DocumentKey(name=name))
    both_ready = threading.Barrier(2)

    def decide_after_the_other(decision):
        both_ready.wait(timeout=10)
        decide(store, name, ["REQ-001"], decision=decision)

    threads = [
        threading.Thread(target=decide_after_the_other, args=(decision,))
        for decision in ("accepted", "not_a_requirement")
    ]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        decisions = load_decisions(store, name)
    finally:
        with migrated_database.begin() as connection:
            connection.execute(
                delete(RequirementDecisionRow).where(
                    RequirementDecisionRow.decided_by == "pm-bob",
                    RequirementDecisionRow.source_document_id.in_(
                        select(SourceDocumentRow.id).where(SourceDocumentRow.name == name)
                    ),
                )
            )
        delete_document_rows(migrated_database, name)

    assert sorted(decision for _, decision in decisions) == ["accepted", "not_a_requirement"]


def test_a_reason_is_stored_with_a_decision(connection):
    store = PostgresSnapshotStore(connection)
    save_version(store, "# v1\n", ["a"], document=DocumentKey(name="pricing"))
    newest = load_newest(store, "pricing")
    decision = RequirementDecision(
        requirement=newest.requirements[0], decision="not_a_requirement", reason="a goal"
    )

    store.save_requirement_decisions(LOCAL_TENANT_ID, newest.set_id, [decision], "pm-bob", "cli")

    review_state = store.load_document_review(LOCAL_TENANT_ID, DocumentKey(name="pricing"))
    assert review_state is not None
    assert review_state.decisions[0].reason == "a goal"


class SlowFakeLLMClient(FakeLLMClient):
    """A FakeLLMClient that takes a while to answer, so two parallel ingests overlap in the call."""

    def __init__(self, delay_seconds: float) -> None:
        super().__init__(EXTRACTION_ANSWER, model="gemma4:cloud")
        self.delay_seconds = delay_seconds
        self.count_guard = threading.Lock()

    def ask_for_json(self, prompt: str, json_schema: dict[str, Any]) -> LLMAnswer:
        with self.count_guard:
            answer = super().ask_for_json(prompt, json_schema)
        time.sleep(self.delay_seconds)
        return answer


def test_two_parallel_ingests_under_the_advisory_lock_pay_once(migrated_database, tmp_path):
    # Real parallel runs need committed rows and two connections, so this test uses the engine
    # and deletes its rows at the end, like the other race tests.
    prd_path = tmp_path / "locked.md"
    prd_path.write_text(PRD_TEXT.replace("Discounts", "Locked"), encoding="utf-8")
    slow_client = SlowFakeLLMClient(delay_seconds=0.3)
    store = PostgresSnapshotStore(migrated_database)
    ingest_lock = PostgresPullRequestLock(migrated_database)
    results = []

    def run_ingest():
        results.append(
            ingest_document(
                prd_path,
                slow_client,
                ledger=JsonLinesLedger(tmp_path / "data" / LEDGER_FILE_NAME),
                document=DocumentKey(name="locked.md"),
                snapshot_store=store,
                snapshot_readers=SNAPSHOT_READERS,
                tenant_id=LOCAL_TENANT_ID,
                run_entries=[],
                ingest_lock=ingest_lock,
            )
        )

    threads = [threading.Thread(target=run_ingest) for _ in range(2)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        with migrated_database.connect() as connection:
            document_id = connection.scalar(
                select(SourceDocumentRow.id).where(SourceDocumentRow.name == "locked.md")
            )
            snapshot_count = connection.scalar(
                select(func.count())
                .select_from(SnapshotRow)
                .where(SnapshotRow.source_document_id == document_id)
            )
            set_count = connection.scalar(
                select(func.count())
                .select_from(RequirementSetRow)
                .where(RequirementSetRow.source_document_id == document_id)
            )
    finally:
        delete_document_rows(migrated_database, "locked.md")

    assert slow_client.call_count == 1
    assert len(results) == 2
    assert snapshot_count == 1
    assert set_count == 1
    assert results[0].requirements == results[1].requirements


def test_a_unique_conflict_on_save_returns_the_stored_set(connection, monkeypatch, caplog):
    # A writer that holds no lock saved the same set first: this save misses it on its lookup,
    # meets uq_requirement_sets_extraction_key, and reads the stored rows instead of failing.
    store = PostgresSnapshotStore(connection)
    snapshot = make_snapshot()
    first = store.save_ingest_result(
        LOCAL_TENANT_ID, DOCUMENT, snapshot, make_requirement_set(snapshot)
    )
    original_find = PostgresSnapshotStore.find_requirement_set_id
    lookup_count = 0

    def miss_the_first_lookup(self, session, tenant_id, snapshot_row, key):
        nonlocal lookup_count
        lookup_count += 1
        if lookup_count == 1:
            return None
        return original_find(self, session, tenant_id, snapshot_row, key)

    monkeypatch.setattr(PostgresSnapshotStore, "find_requirement_set_id", miss_the_first_lookup)
    with caplog.at_level(logging.WARNING):
        second = store.save_ingest_result(
            LOCAL_TENANT_ID, DOCUMENT, snapshot, make_requirement_set(snapshot)
        )

    assert second == first
    assert count_rows(connection, RequirementSetRow) == 1
    assert "uq_requirement_sets_extraction_key" in caplog.text


def test_a_conflict_that_comes_again_is_raised(connection, monkeypatch):
    # The second try must not loop: a conflict that is not "the rows are already there" fails.
    store = PostgresSnapshotStore(connection)
    snapshot = make_snapshot()
    store.save_ingest_result(LOCAL_TENANT_ID, DOCUMENT, snapshot, make_requirement_set(snapshot))
    monkeypatch.setattr(PostgresSnapshotStore, "find_requirement_set_id", lambda *arguments: None)

    with pytest.raises(IntegrityError):
        store.save_ingest_result(
            LOCAL_TENANT_ID, DOCUMENT, snapshot, make_requirement_set(snapshot)
        )


def test_a_refusal_that_no_retry_can_fix_is_raised_at_once(connection, monkeypatch, caplog):
    # A CHECK or a foreign key is a bug, not a parallel save: no retry, no "parallel save" log.
    store = PostgresSnapshotStore(connection)
    snapshot = make_snapshot()
    save_count = 0

    def refuse_the_rows(*arguments):
        nonlocal save_count
        save_count += 1
        # Stands in for psycopg's error: only diag.constraint_name is read.
        refused_row = FakeDriverError("ck_snapshots_source_kind_known")
        raise IntegrityError("INSERT INTO snapshots", {}, refused_row)

    monkeypatch.setattr(PostgresSnapshotStore, "save_ingest_rows", refuse_the_rows)
    with caplog.at_level(logging.WARNING), pytest.raises(IntegrityError):
        store.save_ingest_result(
            LOCAL_TENANT_ID, DOCUMENT, snapshot, make_requirement_set(snapshot)
        )

    assert save_count == 1
    assert "parallel save" not in caplog.text
