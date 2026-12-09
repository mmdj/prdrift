"""The reads behind "prdrift checklist" on a real PostgreSQL (PRD F-45, ADR-0010, ADR-0016).

PostgresRunHistory.load_latest_statuses() returns, per requirement id, the latest DONE or
CONTRADICTED and the latest other status of a document, in one SELECT. PostgresSnapshotStore.
load_document_version() returns one version's set with the decisions made up to it.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Connection, event

from prdrift.adapters.storage.postgres import PostgresSnapshotStore
from prdrift.adapters.storage.postgres_records import PostgresRunHistory
from prdrift.application.accounting import LOCAL_TENANT_ID
from prdrift.application.living_checklist import load_checklist
from prdrift.application.run_history import (
    DocumentCheckRecord,
    PullRequestMerge,
    RunOutcome,
    RunRecord,
)
from prdrift.application.snapshot_store import (
    DocumentKey,
    ExtractionKey,
    RepositoryKey,
    RequirementSet,
)
from prdrift.domain.models import (
    CheckResult,
    Requirement,
    RequirementDecision,
    RequirementStatus,
    Snapshot,
    Status,
)
from prdrift.domain.snapshot import compute_sha256
from tests.fakes import make_requirement

DOCUMENT = DocumentKey(name="pricing")
REPOSITORY = RepositoryKey(host="github", external_id=11, full_name="org/shop")
VERSION_1_TEXT = "# Pricing\n\nOrders of 100 or more get 10% off.\nGift cards get no discount.\n"
VERSION_2_TEXT = VERSION_1_TEXT + "Coupons stack with the discount.\n"
BIG_ORDERS = make_requirement(
    "REQ-001", text="Big orders get 10% off.", quote="Orders of 100 or more get 10% off."
)
GIFT_CARDS = make_requirement(
    "REQ-002", text="Gift cards get no discount.", quote="Gift cards get no discount."
)
COUPONS = make_requirement(
    "REQ-003", text="Coupons stack with the discount.", quote="Coupons stack with the discount."
)
START = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)


def save_version(
    store: PostgresSnapshotStore,
    markdown: str,
    requirements: list[Requirement],
    document: DocumentKey = DOCUMENT,
) -> int:
    """Store the Markdown as the next version of the document; return the id of its set."""
    content_hash = compute_sha256(markdown.encode())
    snapshot = Snapshot(
        source_kind="markdown",
        source_name="pricing.md",
        source_hash=content_hash,
        content_hash=content_hash,
        markdown=markdown,
        anchors=(),
        comments=(),
    )
    key = ExtractionKey(
        content_hash=content_hash, prompt_version="v6", provider="ollama", model="fake-model"
    )
    store.save_ingest_result(
        LOCAL_TENANT_ID, document, snapshot, RequirementSet(key=key, requirements=requirements)
    )
    review_state = store.load_document_review(LOCAL_TENANT_ID, document)
    assert review_state is not None
    return review_state.newest.set_id


def save_check(
    run_history: PostgresRunHistory,
    set_id: int,
    pull_request_number: int,
    statuses: dict[str, Status],
    finished_at: datetime,
    run_id: str | None = None,
    outcome: RunOutcome = "published",
    tenant_id: str = LOCAL_TENANT_ID,
    repository: RepositoryKey = REPOSITORY,
) -> str:
    """Store one finished run that gave these statuses; return its run id."""
    run_id = run_id or uuid.uuid4().hex
    check_result = CheckResult(
        statuses=[
            RequirementStatus(
                req_id=req_id,
                status=status,
                reason=f"{status} in PR {pull_request_number}",
                diff_quote=f"quote of PR {pull_request_number}",
            )
            for req_id, status in statuses.items()
        ],
        undocumented_behaviour=[],
    )
    error_type = None
    if outcome == "failed":
        error_type = "RuntimeError"
    run_history.save_run(
        tenant_id,
        RunRecord(
            run_id=run_id,
            repository=repository,
            pull_request_number=pull_request_number,
            trigger="synchronize",
            delivery_id=None,
            base_sha="b" * 40,
            head_sha="a" * 40,
            diff_hash="d" * 64,
            diff_characters=10,
            masked_secret_counts={},
            check_prompt_version="v5",
            provider="ollama",
            model="fake-model",
            outcome=outcome,
            error_type=error_type,
            made_llm_call=True,
            cost_usd=None,
            started_at=finished_at - timedelta(minutes=1),
            finished_at=finished_at,
            document_checks=[
                DocumentCheckRecord(
                    requirement_set_id=set_id,
                    cache_key="c" * 64,
                    from_cache=False,
                    check_result=check_result,
                )
            ],
        ),
    )
    return run_id


def describe_statuses(judged_statuses) -> list[tuple[str, str, int]]:
    """Return (req_id, status, PR number) per returned status, sorted for comparison."""
    return sorted(
        (judged.status.req_id, judged.status.status, judged.pull_request_number)
        for judged in judged_statuses
    )


@pytest.fixture
def store(connection: Connection) -> PostgresSnapshotStore:
    return PostgresSnapshotStore(connection)


@pytest.fixture
def run_history(connection: Connection) -> PostgresRunHistory:
    return PostgresRunHistory(connection)


def test_the_read_returns_the_latest_decisive_and_the_latest_other_status(store, run_history):
    set_id = save_version(store, VERSION_1_TEXT, [BIG_ORDERS, GIFT_CARDS])
    save_check(run_history, set_id, 1, {"REQ-001": "DONE"}, START)
    save_check(run_history, set_id, 2, {"REQ-001": "NOT_IN_THIS_PR", "REQ-002": "MISSING"}, START)
    save_check(
        run_history,
        set_id,
        3,
        {"REQ-001": "MISSING", "REQ-002": "NEEDS_DECISION"},
        START + timedelta(hours=1),
    )

    judged = run_history.load_latest_statuses(LOCAL_TENANT_ID, DOCUMENT, up_to_version=1)

    assert describe_statuses(judged) == [
        ("REQ-001", "DONE", 1),
        ("REQ-001", "MISSING", 3),
        ("REQ-002", "NEEDS_DECISION", 3),
    ]
    done = next(item for item in judged if item.status.status == "DONE")
    assert done.status.diff_quote == "quote of PR 1"
    assert done.finished_at == START


def test_each_status_says_whether_its_pull_request_is_merged(store, run_history):
    set_id = save_version(store, VERSION_1_TEXT, [BIG_ORDERS, GIFT_CARDS])
    other_repository = RepositoryKey(host="github", external_id=12, full_name="org/admin")
    save_check(run_history, set_id, 1, {"REQ-001": "DONE"}, START)
    save_check(run_history, set_id, 2, {"REQ-002": "DONE"}, START)
    run_history.save_merge(
        LOCAL_TENANT_ID,
        PullRequestMerge(
            repository=REPOSITORY,
            pull_request_number=1,
            merged_at=START + timedelta(hours=1),
            merge_commit_sha="e" * 40,
        ),
    )
    # The same PR number merged in another repository says nothing about PR 2 of this one.
    run_history.save_merge(
        LOCAL_TENANT_ID,
        PullRequestMerge(
            repository=other_repository,
            pull_request_number=2,
            merged_at=START + timedelta(hours=1),
            merge_commit_sha="f" * 40,
        ),
    )

    judged = run_history.load_latest_statuses(LOCAL_TENANT_ID, DOCUMENT, up_to_version=1)

    assert sorted((item.pull_request_number, item.is_merged) for item in judged) == [
        (1, True),
        (2, False),
    ]


def test_a_later_contradicted_is_the_decisive_status(store, run_history):
    set_id = save_version(store, VERSION_1_TEXT, [BIG_ORDERS])
    save_check(run_history, set_id, 1, {"REQ-001": "DONE"}, START)
    save_check(run_history, set_id, 2, {"REQ-001": "CONTRADICTED"}, START + timedelta(hours=1))

    judged = run_history.load_latest_statuses(LOCAL_TENANT_ID, DOCUMENT, up_to_version=1)

    assert describe_statuses(judged) == [("REQ-001", "CONTRADICTED", 2)]


def test_on_the_same_finish_time_the_higher_run_id_wins(store, run_history):
    set_id = save_version(store, VERSION_1_TEXT, [BIG_ORDERS])
    save_check(run_history, set_id, 1, {"REQ-001": "DONE"}, START, run_id="f" * 32)
    save_check(run_history, set_id, 2, {"REQ-001": "CONTRADICTED"}, START, run_id="0" * 32)

    judged = run_history.load_latest_statuses(LOCAL_TENANT_ID, DOCUMENT, up_to_version=1)

    assert [(item.status.status, item.run_id) for item in judged] == [("DONE", "f" * 32)]


def test_a_run_that_was_not_published_does_not_count(store, run_history):
    set_id = save_version(store, VERSION_1_TEXT, [BIG_ORDERS])
    save_check(run_history, set_id, 1, {"REQ-001": "DONE"}, START, outcome="failed")

    assert run_history.load_latest_statuses(LOCAL_TENANT_ID, DOCUMENT, up_to_version=1) == []


def test_a_newer_version_counts_only_up_to_the_version_asked_for(store, run_history):
    version_1_set_id = save_version(store, VERSION_1_TEXT, [BIG_ORDERS, GIFT_CARDS])
    save_check(run_history, version_1_set_id, 1, {"REQ-001": "DONE"}, START)
    version_2_set_id = save_version(store, VERSION_2_TEXT, [BIG_ORDERS, GIFT_CARDS, COUPONS])
    save_check(
        run_history,
        version_2_set_id,
        2,
        {"REQ-001": "NOT_IN_THIS_PR", "REQ-003": "DONE"},
        START + timedelta(hours=1),
    )

    version_1 = run_history.load_latest_statuses(LOCAL_TENANT_ID, DOCUMENT, up_to_version=1)
    version_2 = run_history.load_latest_statuses(LOCAL_TENANT_ID, DOCUMENT, up_to_version=2)

    assert describe_statuses(version_1) == [("REQ-001", "DONE", 1)]
    # Statuses of version 1 still count for version 2: a requirement keeps its id (ADR-0014).
    assert describe_statuses(version_2) == [
        ("REQ-001", "DONE", 1),
        ("REQ-001", "NOT_IN_THIS_PR", 2),
        ("REQ-003", "DONE", 2),
    ]


def test_statuses_of_another_document_are_not_returned(store, run_history):
    other_document = DocumentKey(name="checkout")
    set_id = save_version(store, VERSION_1_TEXT, [BIG_ORDERS], document=other_document)
    save_check(run_history, set_id, 1, {"REQ-001": "DONE"}, START)
    save_version(store, VERSION_1_TEXT, [BIG_ORDERS])

    assert run_history.load_latest_statuses(LOCAL_TENANT_ID, DOCUMENT, up_to_version=1) == []
    assert run_history.load_latest_statuses(LOCAL_TENANT_ID, DocumentKey(name="unknown"), 1) == []


def test_the_read_is_one_select_for_any_number_of_requirements(connection, store, run_history):
    set_id = save_version(store, VERSION_2_TEXT, [BIG_ORDERS, GIFT_CARDS, COUPONS])
    for number in range(1, 6):
        save_check(
            run_history,
            set_id,
            number,
            {"REQ-001": "DONE", "REQ-002": "MISSING", "REQ-003": "NOT_IN_THIS_PR"},
            START + timedelta(minutes=number),
        )
    statements = []

    def remember_statement(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(connection, "before_cursor_execute", remember_statement)
    try:
        judged = run_history.load_latest_statuses(LOCAL_TENANT_ID, DOCUMENT, up_to_version=1)
    finally:
        event.remove(connection, "before_cursor_execute", remember_statement)

    # SAVEPOINT and RELEASE come from the test's transaction; the read itself is one SELECT.
    selects = [statement for statement in statements if statement.lstrip().startswith("SELECT")]
    assert len(selects) == 1
    assert len(judged) == 3


def test_a_version_comes_with_the_decisions_made_up_to_it(store):
    version_1_set_id = save_version(store, VERSION_1_TEXT, [BIG_ORDERS, GIFT_CARDS])
    store.save_requirement_decisions(
        LOCAL_TENANT_ID,
        version_1_set_id,
        [RequirementDecision(requirement=BIG_ORDERS, decision="accepted")],
        decided_by="pm",
        source="cli",
    )
    version_2_set_id = save_version(store, VERSION_2_TEXT, [BIG_ORDERS, GIFT_CARDS, COUPONS])
    store.save_requirement_decisions(
        LOCAL_TENANT_ID,
        version_2_set_id,
        [RequirementDecision(requirement=COUPONS, decision="accepted")],
        decided_by="pm",
        source="cli",
    )

    version_1 = store.load_document_version(LOCAL_TENANT_ID, DOCUMENT, 1)
    version_2 = store.load_document_version(LOCAL_TENANT_ID, DOCUMENT, 2)

    assert version_1 is not None
    assert version_1.newest.set_id == version_1_set_id
    assert version_1.newest.version_number == 1
    assert [decision.requirement.req_id for decision in version_1.decisions] == ["REQ-001"]
    assert version_2 is not None
    assert [decision.requirement.req_id for decision in version_2.decisions] == [
        "REQ-001",
        "REQ-003",
    ]
    assert store.load_document_version(LOCAL_TENANT_ID, DOCUMENT, 3) is None
    assert store.load_document_version(LOCAL_TENANT_ID, DocumentKey(name="unknown"), 1) is None


def test_the_checklist_shows_a_done_of_one_pr_over_a_later_not_in_this_pr(store, run_history):
    set_id = save_version(store, VERSION_1_TEXT, [BIG_ORDERS, GIFT_CARDS])
    store.save_requirement_decisions(
        LOCAL_TENANT_ID,
        set_id,
        [
            RequirementDecision(requirement=BIG_ORDERS, decision="accepted"),
            RequirementDecision(requirement=GIFT_CARDS, decision="accepted"),
        ],
        decided_by="pm",
        source="cli",
    )
    save_check(run_history, set_id, 1, {"REQ-001": "DONE"}, START)
    save_check(run_history, set_id, 2, {"REQ-001": "NOT_IN_THIS_PR"}, START + timedelta(hours=1))

    checklist = load_checklist(DOCUMENT, store, run_history, LOCAL_TENANT_ID)

    assert checklist.version_number == 1
    assert [(item.req_id, item.status) for item in checklist.items] == [
        ("REQ-001", "DONE"),
        ("REQ-002", "NOT CHECKED"),
    ]
    first_item = checklist.items[0]
    assert first_item.source is not None
    assert first_item.source.pull_request_number == 1
