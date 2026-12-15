"""Tenant isolation on a real PostgreSQL: two tenants with the same document, file and diff (NFR-8).

Until Row-Level Security arrives (M7, docs/db_schema_draft.md §6 decision 3), isolation rests on
two layers: every query of the storage adapters takes tenant_id, and composite keys
(tenant_id, id) make a row of one tenant unable to point to a row of another. This module checks
both. Tenant "other" stores everything first; every public storage method is then called for
"local" and must not return a row of "other", and a row of "other" that points to a parent of
"local" is refused by the database.

What it catches: removing any "front door" tenant_id filter fails it. A front door is the query
that first finds rows by a name, a hash or a key (7 of the 19 filters in the Postgres adapters,
checked by a mutation run on 2026-11-24). The other 12 filters are a second lock behind a front
door: they look up rows by an id that a tenant-filtered query of the same call has just returned,
or a composite key or the rolled-back transaction refuses the row anyway. Removing one of them
changes no behaviour, so no test through the public methods can see it; Row-Level Security (M7)
is what checks every query.

Two methods are global on purpose and stay so: a webhook delivery id is unique across GitHub,
and delete_old_deliveries() removes old deliveries of every tenant by age (draft §2.11).

The keys of the older tables (documents, snapshots, requirements) are checked one by one in
test_postgres_constraints.py; here come the rest.
"""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import Connection, insert, select
from sqlalchemy.exc import IntegrityError, NoResultFound

from prdrift.adapters.storage.postgres import (
    AnalysisRunRow,
    PostgresSnapshotStore,
    PullRequestCommentRow,
    PullRequestMergeRow,
    RepositoryRow,
    RequirementDecisionRow,
    RequirementRow,
    RequirementSetRow,
    RequirementStatusRow,
    RunDocumentCheckRow,
    SnapshotSectionRow,
    TenantRow,
    WebhookDeliveryRow,
)
from prdrift.adapters.storage.postgres_records import (
    PostgresCheckCache,
    PostgresDeliveryLog,
    PostgresLedger,
    PostgresPullRequestCommentStore,
    PostgresRunHistory,
)
from prdrift.adapters.storage.postgres_section_index import PostgresSectionIndex
from prdrift.adapters.storage.pull_request_locks import PostgresPullRequestLock
from prdrift.application.accounting import LOCAL_TENANT_ID, LedgerEntry
from prdrift.application.check_cache import make_check_cache_key
from prdrift.application.publisher import PullRequestComment
from prdrift.application.pull_request_lock import PullRequestLockKey
from prdrift.application.run_history import (
    DocumentCheckRecord,
    PullRequestMerge,
    RunRecord,
)
from prdrift.application.section_index import (
    DocumentVersion,
    EmbeddedSection,
    EmbeddingModelKey,
)
from prdrift.application.snapshot_store import (
    DocumentKey,
    ExtractionKey,
    RepositoryKey,
    RequirementSet,
)
from prdrift.application.storage_errors import StorageWriteError
from prdrift.domain.models import (
    CheckResult,
    RequirementDecision,
    RequirementStatus,
    Snapshot,
)
from prdrift.domain.snapshot import compute_sha256
from tests.fakes import make_requirement

OTHER_TENANT_ID = "other"
# The same name, the same file and the same diff in both tenants.
DOCUMENT = DocumentKey(name="pricing")
PRD_TEXT = "# Pricing\n\nOrders of 100 or more get 10% off.\n"
DIFF = "+    return total * 0.9\n"
# A repository belongs to one tenant (draft §2.2), so each tenant has its own GitHub repository.
LOCAL_REPOSITORY = RepositoryKey(host="github", external_id=1, full_name="local-org/shop")
OTHER_REPOSITORY = RepositoryKey(host="github", external_id=2, full_name="other-org/shop")
PULL_REQUEST_NUMBER = 7
EXTRACTION_KEY = ExtractionKey(
    content_hash=compute_sha256(PRD_TEXT.encode()),
    prompt_version="v6",
    provider="ollama",
    model="fake-model",
)
REQUIREMENTS = [
    make_requirement("REQ-001", text="Big orders get 10% off.", quote="Orders of 100 or more")
]
# The tenant is also inside a real cache key. The key of "local" is used for both tenants here,
# so the test checks the WHERE of the cache table alone, not the key.
CACHE_KEY = make_check_cache_key(
    tenant_id=LOCAL_TENANT_ID,
    content_hash=EXTRACTION_KEY.content_hash,
    requirements=REQUIREMENTS,
    diff=DIFF,
    extraction_prompt_version="v6",
    check_prompt_version="v5",
    provider="ollama",
    model="fake-model",
)


DOCUMENT_VERSION = DocumentVersion(document=DOCUMENT, version_number=1)
EMBEDDING_MODEL = EmbeddingModelKey(name="fake-model", revision="revision-1")
SECTION_VECTOR = [1.0] + [0.0] * 7


def save_section(connection: Connection, tenant_id: str) -> None:
    """Store one section of the document; only its text tells the tenants apart."""
    section = EmbeddedSection(
        anchor_id="p-0000", text=f"Section of {tenant_id}.", vector=SECTION_VECTOR
    )
    PostgresSectionIndex(connection).save_sections(
        tenant_id, DOCUMENT_VERSION, EMBEDDING_MODEL, [section]
    )


def make_snapshot() -> Snapshot:
    return Snapshot(
        source_kind="markdown",
        source_name="pricing.md",
        source_hash=compute_sha256(PRD_TEXT.encode()),
        content_hash=EXTRACTION_KEY.content_hash,
        markdown=PRD_TEXT,
        anchors=(),
        comments=(),
    )


def make_check_result(reason: str) -> CheckResult:
    return CheckResult(
        statuses=[
            RequirementStatus(
                req_id="REQ-001", status="DONE", reason=reason, diff_quote="return total * 0.9"
            )
        ],
        undocumented_behaviour=[],
    )


def make_ledger_entry(tenant_id: str, model: str) -> LedgerEntry:
    return LedgerEntry(
        timestamp="2026-11-23T10:00:00+00:00",
        run_id=uuid.uuid4().hex,
        tenant_id=tenant_id,
        provider="ollama",
        model=model,
        model_version=None,
        prompt_name="check_pr",
        prompt_version="v5",
        input_hash="0" * 64,
        input_tokens=None,
        output_tokens=None,
        cache_read_input_tokens=None,
        cache_write_input_tokens=None,
        duration_ms=10,
        cost_usd=None,
        stop_reason="stop",
        error_type=None,
        ok=True,
    )


def make_run(repository: RepositoryKey, document_checks: list[DocumentCheckRecord]) -> RunRecord:
    now = datetime.now(UTC)
    return RunRecord(
        run_id=uuid.uuid4().hex,
        repository=repository,
        pull_request_number=PULL_REQUEST_NUMBER,
        trigger="synchronize",
        delivery_id=None,
        base_sha="b" * 40,
        head_sha="a" * 40,
        diff_hash=compute_sha256(DIFF.encode()),
        diff_characters=len(DIFF),
        masked_secret_counts={},
        check_prompt_version="v5",
        provider="ollama",
        model="fake-model",
        outcome="published",
        error_type=None,
        made_llm_call=False,
        cost_usd=0.0,
        started_at=now,
        finished_at=now,
        document_checks=document_checks,
    )


def save_document(store: PostgresSnapshotStore, tenant_id: str, document: DocumentKey) -> int:
    """Store the PRD under the document for the tenant and return the id of its set."""
    store.save_ingest_result(
        tenant_id,
        document,
        make_snapshot(),
        RequirementSet(key=EXTRACTION_KEY, requirements=REQUIREMENTS),
    )
    review = store.load_document_review(tenant_id, document)
    assert review is not None
    return review.newest.set_id


def save_everything(connection: Connection, tenant_id: str, repository: RepositoryKey) -> int:
    """Write a row of every kind for the tenant through the adapters; return the set id."""
    store = PostgresSnapshotStore(connection)
    set_id = save_document(store, tenant_id, DOCUMENT)
    save_document(store, tenant_id, DocumentKey(name="docs/pricing.md", repository=repository))
    store.save_requirement_decisions(
        tenant_id,
        set_id,
        [RequirementDecision(requirement=REQUIREMENTS[0], decision="accepted")],
        decided_by=f"pm-{tenant_id}",
        source="pr_command",
    )
    save_section(connection, tenant_id)
    PostgresLedger(connection).append_entry(make_ledger_entry(tenant_id, f"{tenant_id}-model"))
    PostgresCheckCache(connection).save_check_result(
        tenant_id, CACHE_KEY, make_check_result(f"checked for {tenant_id}")
    )
    PostgresPullRequestCommentStore(connection).save_comment(
        tenant_id,
        repository,
        PULL_REQUEST_NUMBER,
        PullRequestComment(
            comment_id=100, node_id=f"node-{tenant_id}", result_fingerprint="f" * 64
        ),
    )
    document_check = DocumentCheckRecord(
        requirement_set_id=set_id,
        cache_key=CACHE_KEY.cache_key,
        from_cache=False,
        check_result=make_check_result(f"checked for {tenant_id}"),
    )
    run_history = PostgresRunHistory(connection)
    run_history.save_run(tenant_id, make_run(repository, [document_check]))
    run_history.save_merge(
        tenant_id,
        PullRequestMerge(
            repository=repository,
            pull_request_number=PULL_REQUEST_NUMBER,
            merged_at=datetime(2026, 11, 23, 10, 0, tzinfo=UTC),
            merge_commit_sha="c" * 40,
        ),
    )
    return set_id


@pytest.fixture
def other_tenant_set_id(connection: Connection) -> int:
    """Store everything for tenant "other"; return its set id, which a few tests need."""
    connection.execute(insert(TenantRow).values(tenant_id=OTHER_TENANT_ID, display_name="Other"))
    return save_everything(connection, OTHER_TENANT_ID, OTHER_REPOSITORY)


# Every storage function called for "local" returns nothing of "other".


def test_the_snapshot_store_finds_no_document_of_another_tenant(connection, other_tenant_set_id):
    store = PostgresSnapshotStore(connection)

    assert store.find_snapshot_by_source_hash(LOCAL_TENANT_ID, make_snapshot().source_hash) is None
    assert store.load_requirements(LOCAL_TENANT_ID, EXTRACTION_KEY) is None
    assert store.load_document_review(LOCAL_TENANT_ID, DOCUMENT) is None
    prd_file = DocumentKey(name="docs/pricing.md", repository=OTHER_REPOSITORY)
    assert store.load_document_review(LOCAL_TENANT_ID, prd_file) is None


def test_the_same_document_in_both_tenants_gives_each_its_own_set_and_decisions(
    connection, other_tenant_set_id
):
    store = PostgresSnapshotStore(connection)

    local_set_id = save_document(store, LOCAL_TENANT_ID, DOCUMENT)

    assert local_set_id != other_tenant_set_id
    set_tenant = connection.scalar(
        select(RequirementSetRow.tenant_id).where(RequirementSetRow.id == local_set_id)
    )
    assert set_tenant == LOCAL_TENANT_ID
    review = store.load_document_review(LOCAL_TENANT_ID, DOCUMENT)
    # "other" accepted its requirement; "local" decided nothing yet.
    assert review is not None
    assert review.decisions == []
    assert [requirement.req_id for requirement in review.newest.requirements] == ["REQ-001"]


def test_a_decision_on_a_set_of_another_tenant_is_refused(connection, other_tenant_set_id):
    store = PostgresSnapshotStore(connection)
    decision = RequirementDecision(requirement=REQUIREMENTS[0], decision="not_a_requirement")

    with pytest.raises(NoResultFound):
        store.save_requirement_decisions(
            LOCAL_TENANT_ID,
            other_tenant_set_id,
            [decision],
            decided_by="pm-local",
            source="pr_command",
        )

    local_decision_id = connection.scalar(
        select(RequirementDecisionRow.id).where(RequirementDecisionRow.tenant_id == LOCAL_TENANT_ID)
    )
    assert local_decision_id is None


def test_a_search_finds_only_the_sections_of_its_own_tenant(connection, other_tenant_set_id):
    index = PostgresSectionIndex(connection)

    def find_texts(tenant_id: str) -> list[str]:
        found = index.find_nearest(
            tenant_id, DOCUMENT_VERSION, EMBEDDING_MODEL, SECTION_VECTOR, limit=10
        )
        return [section.text for section in found]

    # "other" has stored the document and its section, "local" nothing yet.
    assert find_texts(LOCAL_TENANT_ID) == []

    save_document(PostgresSnapshotStore(connection), LOCAL_TENANT_ID, DOCUMENT)
    save_section(connection, LOCAL_TENANT_ID)

    assert find_texts(LOCAL_TENANT_ID) == ["Section of local."]
    assert find_texts(OTHER_TENANT_ID) == ["Section of other."]


def test_the_ledger_totals_count_only_the_tenants_own_calls(connection, other_tenant_set_id):
    ledger = PostgresLedger(connection)
    ledger.append_entry(make_ledger_entry(LOCAL_TENANT_ID, "local-model"))

    assert set(ledger.sum_by_model(LOCAL_TENANT_ID)) == {("llm", "ollama", "local-model")}
    assert set(ledger.sum_by_model(OTHER_TENANT_ID)) == {("llm", "ollama", "other-model")}


def test_an_imported_call_of_one_tenant_is_new_for_another(connection, other_tenant_set_id):
    ledger = PostgresLedger(connection)
    other_entry = make_ledger_entry(OTHER_TENANT_ID, "shared-model")
    ledger.append_entry(other_entry)
    # The same call, line by line, but of "local": it is not "already stored".
    local_entry = other_entry.model_copy(update={"tenant_id": LOCAL_TENANT_ID})

    counts = ledger.import_entries([local_entry])

    assert (counts.added, counts.already_stored) == (1, 0)


def test_the_check_cache_hits_only_inside_the_tenant(connection, other_tenant_set_id):
    cache = PostgresCheckCache(connection)

    assert cache.load_check_result(LOCAL_TENANT_ID, CACHE_KEY) is None

    # The same key for "local" adds a row of its own and leaves the row of "other" as it was.
    cache.save_check_result(LOCAL_TENANT_ID, CACHE_KEY, make_check_result("checked for local"))
    local_result = cache.load_check_result(LOCAL_TENANT_ID, CACHE_KEY)
    other_result = cache.load_check_result(OTHER_TENANT_ID, CACHE_KEY)
    assert local_result is not None
    assert other_result is not None
    assert local_result.statuses[0].reason == "checked for local"
    assert other_result.statuses[0].reason == "checked for other"


def test_a_pull_request_comment_of_another_tenant_is_not_found_or_overwritten(
    connection, other_tenant_set_id
):
    comment_store = PostgresPullRequestCommentStore(connection)
    local_comment = PullRequestComment(
        comment_id=200, node_id="node-local", result_fingerprint="e" * 64
    )

    assert (
        comment_store.load_comment(LOCAL_TENANT_ID, OTHER_REPOSITORY, PULL_REQUEST_NUMBER) is None
    )
    with pytest.raises(StorageWriteError):
        comment_store.save_comment(
            LOCAL_TENANT_ID, OTHER_REPOSITORY, PULL_REQUEST_NUMBER, local_comment
        )

    stored = comment_store.load_comment(OTHER_TENANT_ID, OTHER_REPOSITORY, PULL_REQUEST_NUMBER)
    assert stored is not None
    assert stored.node_id == "node-other"


def test_a_run_or_merge_naming_a_repository_of_another_tenant_is_refused(
    connection, other_tenant_set_id
):
    run_history = PostgresRunHistory(connection)
    merge = PullRequestMerge(
        repository=OTHER_REPOSITORY,
        pull_request_number=8,
        merged_at=datetime(2026, 11, 23, 11, 0, tzinfo=UTC),
        merge_commit_sha="d" * 40,
    )

    with pytest.raises(StorageWriteError):
        run_history.save_run(LOCAL_TENANT_ID, make_run(OTHER_REPOSITORY, []))
    with pytest.raises(StorageWriteError):
        run_history.save_merge(LOCAL_TENANT_ID, merge)

    local_run_id = connection.scalar(
        select(AnalysisRunRow.run_id).where(AnalysisRunRow.tenant_id == LOCAL_TENANT_ID)
    )
    assert local_run_id is None


def test_a_run_that_checked_a_set_of_another_tenant_is_refused(connection, other_tenant_set_id):
    # The repository is the tenant's own, but the document check names the set of "other".
    document_check = DocumentCheckRecord(
        requirement_set_id=other_tenant_set_id,
        cache_key=CACHE_KEY.cache_key,
        from_cache=False,
        check_result=make_check_result("checked for local"),
    )
    run = make_run(LOCAL_REPOSITORY, [document_check])

    with pytest.raises(StorageWriteError):
        PostgresRunHistory(connection).save_run(LOCAL_TENANT_ID, run)

    stored_run = connection.scalar(
        select(AnalysisRunRow.run_id).where(AnalysisRunRow.run_id == uuid.UUID(run.run_id))
    )
    assert stored_run is None


def test_the_latest_statuses_of_the_same_document_come_only_from_the_tenants_own_runs(
    connection, other_tenant_set_id
):
    # "other" has a DONE for REQ-001 of "pricing" version 1; "local" stores the same document.
    store = PostgresSnapshotStore(connection)
    run_history = PostgresRunHistory(connection)
    local_set_id = save_document(store, LOCAL_TENANT_ID, DOCUMENT)

    assert run_history.load_latest_statuses(LOCAL_TENANT_ID, DOCUMENT, up_to_version=1) == []

    document_check = DocumentCheckRecord(
        requirement_set_id=local_set_id,
        cache_key=CACHE_KEY.cache_key,
        from_cache=False,
        check_result=make_check_result("checked for local"),
    )
    run_history.save_run(LOCAL_TENANT_ID, make_run(LOCAL_REPOSITORY, [document_check]))

    statuses = run_history.load_latest_statuses(LOCAL_TENANT_ID, DOCUMENT, up_to_version=1)
    assert [judged.status.reason for judged in statuses] == ["checked for local"]
    other_statuses = run_history.load_latest_statuses(OTHER_TENANT_ID, DOCUMENT, up_to_version=1)
    assert [judged.status.reason for judged in other_statuses] == ["checked for other"]


def test_a_document_version_of_another_tenant_is_not_found(connection, other_tenant_set_id):
    store = PostgresSnapshotStore(connection)

    assert store.load_document_version(LOCAL_TENANT_ID, DOCUMENT, 1) is None


def test_delivery_ids_are_global_on_purpose(connection, other_tenant_set_id):
    # Draft §2.11: a GitHub delivery id is unique across GitHub, and the dedupe runs before the
    # tenant is trusted. A repeat is a repeat whichever tenant it is recorded under.
    delivery_log = PostgresDeliveryLog(connection)
    delivery_id = str(uuid.uuid4())

    assert delivery_log.remember_delivery(
        OTHER_TENANT_ID, delivery_id=delivery_id, event="pull_request", action="opened"
    )
    assert not delivery_log.remember_delivery(
        LOCAL_TENANT_ID, delivery_id=delivery_id, event="pull_request", action="opened"
    )


def test_the_same_pull_request_number_in_two_tenants_takes_two_locks(migrated_database):
    # One wait second: if both keys took one lock, the inner block would fail fast.
    pull_request_lock = PostgresPullRequestLock(migrated_database, wait_seconds=1)
    other_key = PullRequestLockKey(
        tenant_id=OTHER_TENANT_ID, repository_id=1, pull_request_number=PULL_REQUEST_NUMBER
    )
    local_key = PullRequestLockKey(
        tenant_id=LOCAL_TENANT_ID, repository_id=1, pull_request_number=PULL_REQUEST_NUMBER
    )
    # Both blocks run: one shared lock would raise "lock timeout" here and fail the test with it.
    with pull_request_lock.hold(other_key), pull_request_lock.hold(local_key):
        pass


# A row of "other" that points to a parent of "local" is refused by its composite key.


def find_local_parents(connection: Connection) -> dict[str, object]:
    """Store everything for "local" and return the ids its rows got."""
    local_set_id = save_everything(connection, LOCAL_TENANT_ID, LOCAL_REPOSITORY)
    return {
        "set_id": local_set_id,
        "document_id": connection.scalar(
            select(RequirementSetRow.source_document_id).where(RequirementSetRow.id == local_set_id)
        ),
        "snapshot_id": connection.scalar(
            select(RequirementSetRow.snapshot_id).where(RequirementSetRow.id == local_set_id)
        ),
        "repository_id": connection.scalar(
            select(RepositoryRow.id).where(RepositoryRow.tenant_id == LOCAL_TENANT_ID)
        ),
        "run_id": connection.scalar(
            select(AnalysisRunRow.run_id).where(AnalysisRunRow.tenant_id == LOCAL_TENANT_ID)
        ),
        "check_id": connection.scalar(
            select(RunDocumentCheckRow.id).where(RunDocumentCheckRow.tenant_id == LOCAL_TENANT_ID)
        ),
        "requirement_id": connection.scalar(
            select(RequirementRow.id).where(RequirementRow.requirement_set_id == local_set_id)
        ),
    }


def make_child_row(child_kind: str, parents: dict[str, object]) -> tuple[type, dict[str, object]]:
    """Return a table and the values of a row of "other" that points to parents of "local"."""
    now = datetime.now(UTC)
    if child_kind == "decision":
        return RequirementDecisionRow, {
            "tenant_id": OTHER_TENANT_ID,
            "source_document_id": parents["document_id"],
            "requirement_set_id": parents["set_id"],
            "quote_key": "0" * 64,
            "content_hash": "0" * 64,
            "decision": "accepted",
            "requirement": {"text": "x"},
            "decided_by": "pm-other",
            "decided_at": now,
            "decision_source": "pr_command",
        }
    if child_kind == "section":
        return SnapshotSectionRow, {
            "tenant_id": OTHER_TENANT_ID,
            "snapshot_id": parents["snapshot_id"],
            "cutter_version": 1,
            "anchor_id": "p-0000",
            "part_number": 1,
            "text": "x",
            "model_name": "fake-model",
            "model_revision": "revision-1",
            "embedding": SECTION_VECTOR,
            "created_at": now,
        }
    if child_kind == "run":
        return AnalysisRunRow, {
            "run_id": uuid.uuid4(),
            "tenant_id": OTHER_TENANT_ID,
            "repository_id": parents["repository_id"],
            "trigger": "synchronize",
            "check_prompt_version": "v5",
            "provider": "ollama",
            "model": "fake-model",
            "outcome": "published",
            "made_llm_call": False,
            "started_at": now,
            "finished_at": now,
        }
    if child_kind == "document_check":
        return RunDocumentCheckRow, {
            "tenant_id": OTHER_TENANT_ID,
            "run_id": parents["run_id"],
            "requirement_set_id": parents["set_id"],
            "cache_key": "0" * 64,
            "from_cache": False,
            "undocumented_behaviour": [],
        }
    if child_kind == "status":
        return RequirementStatusRow, {
            "tenant_id": OTHER_TENANT_ID,
            "run_document_check_id": parents["check_id"],
            "requirement_set_id": parents["set_id"],
            "requirement_id": parents["requirement_id"],
            "status": "DONE",
            "reason": "x",
        }
    if child_kind == "comment":
        return PullRequestCommentRow, {
            "tenant_id": OTHER_TENANT_ID,
            "repository_id": parents["repository_id"],
            "pull_request_number": 9,
            "comment_id": 1,
            "node_id": "node",
            "result_fingerprint": "0" * 64,
            "updated_at": now,
        }
    if child_kind == "merge":
        return PullRequestMergeRow, {
            "tenant_id": OTHER_TENANT_ID,
            "repository_id": parents["repository_id"],
            "pull_request_number": 9,
            "merged_at": now,
            "merge_commit_sha": "c" * 40,
        }
    # A delivery: its repository_id is NULL today, but its key already guards it.
    return WebhookDeliveryRow, {
        "delivery_id": str(uuid.uuid4()),
        "tenant_id": OTHER_TENANT_ID,
        "repository_id": parents["repository_id"],
        "event": "pull_request",
        "action": "opened",
        "received_at": now,
        "status": "received",
        "updated_at": now,
    }


@pytest.mark.parametrize(
    ("child_kind", "key_name"),
    [
        ("decision", "fk_requirement_decisions"),
        ("section", "fk_snapshot_sections_tenant_id_snapshot_id_snapshots"),
        ("run", "fk_analysis_runs_tenant_id_repository_id_repositories"),
        ("document_check", "fk_run_document_checks"),
        ("status", "fk_requirement_statuses"),
        ("comment", "fk_pull_request_comments_tenant_id_repository_id_repositories"),
        ("merge", "fk_pull_request_merges_tenant_id_repository_id_repositories"),
        ("delivery", "fk_webhook_deliveries_tenant_id_repository_id_repositories"),
    ],
)
def test_a_row_pointing_to_a_parent_of_another_tenant_is_refused(
    connection, other_tenant_set_id, child_kind, key_name
):
    parents = find_local_parents(connection)
    row_class, values = make_child_row(child_kind, parents)

    # The key's name in the error proves why the row was refused: its parent is of another
    # tenant, not a typo in the row. A SAVEPOINT: the refused INSERT rolls back only itself.
    with pytest.raises(IntegrityError, match=key_name), connection.begin_nested():
        connection.execute(insert(row_class).values(values))
