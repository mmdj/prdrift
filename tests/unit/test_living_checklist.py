from collections.abc import Iterable
from datetime import UTC, datetime

import pytest

from prdrift.application.living_checklist import ChecklistError, load_checklist
from prdrift.application.snapshot_store import (
    DocumentKey,
    DocumentReviewState,
    StoredRequirementSet,
)
from prdrift.domain.checklist import JudgedStatus
from prdrift.domain.models import RequirementDecision, RequirementStatus, Snapshot
from tests.fakes import UnusedRunHistory, UnusedSnapshotStore, make_requirement

DOCUMENT = DocumentKey(name="pricing")
MARKDOWN = "Orders of 100 or more get 10% off.\nGift cards get no discount.\n"
BIG_ORDERS = make_requirement(
    "REQ-001", text="Big orders get 10% off.", quote="Orders of 100 or more get 10% off."
)
GIFT_CARDS = make_requirement(
    "REQ-002", text="Gift cards get no discount.", quote="Gift cards get no discount."
)
FINISHED_AT = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)


def make_state(version_number, requirements, decisions=(), markdown=MARKDOWN):
    snapshot = Snapshot(
        source_kind="markdown",
        source_name="pricing.md",
        source_hash="a" * 64,
        content_hash="b" * 64,
        markdown=markdown,
        anchors=(),
        comments=(),
    )
    return DocumentReviewState(
        newest=StoredRequirementSet(
            set_id=version_number,
            version_number=version_number,
            snapshot=snapshot,
            requirements=list(requirements),
        ),
        decisions=list(decisions),
    )


def accept(*requirements):
    return [
        RequirementDecision(requirement=requirement, decision="accepted")
        for requirement in requirements
    ]


class VersionStore(UnusedSnapshotStore):
    """A snapshot store with the versions of one document, the last one the newest."""

    def __init__(self, *states: DocumentReviewState) -> None:
        self.states = {state.newest.version_number: state for state in states}

    def load_document_review(
        self, tenant_id: str, document: DocumentKey
    ) -> DocumentReviewState | None:
        if document != DOCUMENT or not self.states:
            return None
        return self.states[max(self.states)]

    def load_document_version(
        self, tenant_id: str, document: DocumentKey, version_number: int
    ) -> DocumentReviewState | None:
        if document != DOCUMENT:
            return None
        return self.states.get(version_number)


class StatusHistory(UnusedRunHistory):
    """A run history that returns its statuses and remembers what it was asked."""

    def __init__(self, judged_statuses: Iterable[JudgedStatus] = ()) -> None:
        self.judged_statuses = list(judged_statuses)
        self.asked_versions: list[int] = []

    def load_latest_statuses(
        self, tenant_id: str, document: DocumentKey, up_to_version: int
    ) -> list[JudgedStatus]:
        self.asked_versions.append(up_to_version)
        return self.judged_statuses


def judge(req_id, status, pull_request_number=5, is_merged=True):
    return JudgedStatus(
        status=RequirementStatus(req_id=req_id, status=status, reason="why"),
        repository="github/11",
        pull_request_number=pull_request_number,
        is_merged=is_merged,
        run_id="a" * 32,
        finished_at=FINISHED_AT,
    )


def test_the_newest_approved_version_gets_its_statuses():
    store = VersionStore(make_state(1, [BIG_ORDERS, GIFT_CARDS], accept(BIG_ORDERS, GIFT_CARDS)))
    history = StatusHistory([judge("REQ-001", "DONE")])

    checklist = load_checklist(DOCUMENT, store, history, "local")

    assert checklist.version_number == 1
    assert [(item.req_id, item.status) for item in checklist.items] == [
        ("REQ-001", "DONE"),
        ("REQ-002", "NOT CHECKED"),
    ]
    assert history.asked_versions == [1]


def test_only_accepted_requirements_are_in_the_checklist():
    store = VersionStore(make_state(1, [BIG_ORDERS, GIFT_CARDS], accept(BIG_ORDERS)))

    checklist = load_checklist(DOCUMENT, store, StatusHistory(), "local")

    assert [item.req_id for item in checklist.items] == ["REQ-001"]


def test_an_older_version_is_built_from_its_own_set_and_statuses():
    version_1 = make_state(1, [BIG_ORDERS], accept(BIG_ORDERS))
    version_2 = make_state(2, [BIG_ORDERS, GIFT_CARDS], accept(BIG_ORDERS, GIFT_CARDS))
    history = StatusHistory()

    checklist = load_checklist(DOCUMENT, VersionStore(version_1, version_2), history, "local", 1)

    assert checklist.version_number == 1
    assert [item.req_id for item in checklist.items] == ["REQ-001"]
    assert history.asked_versions == [1]


def test_the_newest_version_without_decisions_has_no_approved_list():
    store = VersionStore(make_state(1, [BIG_ORDERS]))
    history = StatusHistory()

    checklist = load_checklist(DOCUMENT, store, history, "local")

    assert not checklist.has_approved_list
    assert checklist.items == ()
    # No list to show, so no statuses are read.
    assert history.asked_versions == []


def test_a_version_asked_for_by_number_that_was_never_approved_is_an_error():
    store = VersionStore(make_state(1, [BIG_ORDERS]), make_state(2, [BIG_ORDERS]))

    with pytest.raises(ChecklistError, match="version 1 of pricing has no approved requirements"):
        load_checklist(DOCUMENT, store, StatusHistory(), "local", 1)


def test_the_newest_version_asked_for_by_number_that_was_never_approved_is_an_error():
    store = VersionStore(make_state(1, [BIG_ORDERS]))

    with pytest.raises(ChecklistError, match="version 1 of pricing has no approved requirements"):
        load_checklist(DOCUMENT, store, StatusHistory(), "local", 1)


def test_every_requirement_rejected_gives_an_approved_empty_list():
    rejected = [RequirementDecision(requirement=BIG_ORDERS, decision="not_a_requirement")]
    store = VersionStore(make_state(1, [BIG_ORDERS], rejected))

    checklist = load_checklist(DOCUMENT, store, StatusHistory(), "local")

    assert checklist.has_approved_list
    assert checklist.items == ()


def test_a_lost_requirement_stays_in_the_checklist():
    # Accepted in version 1; the extraction of version 2 dropped it while the PRD still has it.
    version_2 = make_state(2, [GIFT_CARDS], accept(BIG_ORDERS, GIFT_CARDS))

    checklist = load_checklist(DOCUMENT, VersionStore(version_2), StatusHistory(), "local")

    assert [item.req_id for item in checklist.items] == ["REQ-001", "REQ-002"]


def test_an_unknown_document_is_an_error():
    with pytest.raises(ChecklistError, match="no document is registered under the name 'other'"):
        load_checklist(DocumentKey(name="other"), VersionStore(), StatusHistory(), "local")


def test_a_version_the_document_does_not_have_is_an_error():
    store = VersionStore(make_state(1, [BIG_ORDERS], accept(BIG_ORDERS)))

    with pytest.raises(ChecklistError, match="pricing has no version 4; the newest is version 1"):
        load_checklist(DOCUMENT, store, StatusHistory(), "local", 4)


def test_an_accepted_requirement_without_a_prd_quote_is_not_in_the_checklist():
    invented = make_requirement("REQ-003", text="Refunds take 3 days.", quote="Refunds: 3 days.")
    state = make_state(1, [BIG_ORDERS, invented], accept(BIG_ORDERS, invented))

    checklist = load_checklist(
        DOCUMENT, VersionStore(state), StatusHistory([judge("REQ-003", "DONE")]), "local"
    )

    assert [item.req_id for item in checklist.items] == ["REQ-001"]


def test_a_version_with_only_invented_quotes_accepted_has_no_approved_requirements():
    invented = make_requirement("REQ-003", text="Refunds take 3 days.", quote="Refunds: 3 days.")
    store = VersionStore(make_state(1, [invented], accept(invented)))

    assert not load_checklist(DOCUMENT, store, StatusHistory(), "local").has_approved_list
    with pytest.raises(ChecklistError, match="version 1 of pricing has no approved requirements"):
        load_checklist(DOCUMENT, store, StatusHistory(), "local", 1)
