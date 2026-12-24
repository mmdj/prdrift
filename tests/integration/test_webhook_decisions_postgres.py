"""The webhook path with PostgresSnapshotStore: a prd: file or a Jira card is extracted, decided
on, checked.

The unit tests use a fake store; this test proves that the webhook and the real store agree on
document keys, versions and decisions (review of DRIFT-15).
"""

from dataclasses import replace

from prdrift.adapters.storage.postgres import PostgresSnapshotStore
from tests.fakes import FakeLLMClient
from tests.unit.test_process_pull_request_event import (
    ANSWER_WITH_AN_INVENTED_QUOTE,
    BASE_SHA,
    FULL_ANSWER,
    PRD_PATH,
    PRD_TEXT,
    make_comment_event,
    make_file_storage,
    make_github,
    run_event,
)
from tests.unit.test_pull_request_jira_card import (
    CARD_DOCUMENT,
    FakeTaskReader,
    make_branch_github,
    make_card,
)


def make_postgres_storage(connection, tmp_path):
    return replace(
        make_file_storage(tmp_path / "data"), snapshot_store=PostgresSnapshotStore(connection)
    )


def test_a_prd_file_is_checked_only_after_the_pm_accepts_it(connection, tmp_path):
    github = make_github()
    llm_client = FakeLLMClient(FULL_ANSWER)
    storage = make_postgres_storage(connection, tmp_path)

    # 1. First push: the list is extracted and waits; nothing is checked.
    run_event(github, llm_client, tmp_path, storage=storage)
    first_body = github.published[-1][2]
    assert "Not checked: no requirement of this document is accepted yet." in first_body
    assert "Version 1: 2 requirements waiting for a decision" in first_body

    # 2. The PM accepts one requirement and rejects the other in the PR.
    run_event(
        github,
        llm_client,
        tmp_path,
        storage=storage,
        event=make_comment_event(body=f"/drift approve {PRD_PATH} REQ-001"),
    )
    run_event(
        github,
        llm_client,
        tmp_path,
        storage=storage,
        event=make_comment_event(body=f"/drift reject {PRD_PATH} REQ-002"),
    )
    decided_body = github.published[-1][2]
    assert "Marked REQ-002" in decided_body
    assert "Checked 1 requirement of version 1, accepted by the PM." in decided_body
    assert "Waiting for the PM" not in decided_body

    # 3. The PRD gets a new sentence: only it waits, the accepted one is still checked.
    github.files[(PRD_PATH, BASE_SHA)] = PRD_TEXT + "\nGift cards get no discount.\n"
    llm_client.answer_text = FULL_ANSWER.replace(
        '"requirements": [',
        '"requirements": [{"text": "Gift cards get no discount.", '
        '"quote": "Gift cards get no discount.", "category": "functional"}, ',
        1,
    )
    run_event(github, llm_client, tmp_path, storage=storage)
    new_version_body = github.published[-1][2]
    assert "Checked 1 requirement of version 2, accepted by the PM." in new_version_body
    assert "Version 2: 1 requirement waiting for a decision" in new_version_body
    assert "- New REQ-003: Gift cards get no discount." in new_version_body


def test_a_changed_card_becomes_a_new_version_and_keeps_its_approvals(connection, tmp_path):
    github = make_branch_github()
    llm_client = FakeLLMClient(FULL_ANSWER)
    storage = make_postgres_storage(connection, tmp_path)
    task_reader = FakeTaskReader()

    # 1. First push: the card is read and its list waits for the PM.
    run_event(github, llm_client, tmp_path, storage=storage, read_tracker_task=task_reader)
    assert "#### Jira card: DRIFT-41, version 1" in github.published[-1][2]

    # 2. The PM accepts the list in the PR.
    run_event(
        github,
        llm_client,
        tmp_path,
        storage=storage,
        event=make_comment_event(body=f"/drift approve {CARD_DOCUMENT}"),
        read_tracker_task=task_reader,
    )
    assert "Checked 2 requirements of version 1, accepted by the PM." in github.published[-1][2]

    # 3. The card gets a new line before the next push: a new version; the accepted requirements
    # keep their approval by quote, only the new one waits.
    task_reader.task = make_card(
        done_when_lines=(
            "Orders of 100 or more get 10% off.",
            "The discount is capped at 50.",
            "Gift cards get no discount.",
        )
    )
    llm_client.answer_text = FULL_ANSWER.replace(
        '"requirements": [',
        '"requirements": [{"text": "Gift cards get no discount.", '
        '"quote": "Gift cards get no discount.", "category": "functional"}, ',
        1,
    )
    run_event(github, llm_client, tmp_path, storage=storage, read_tracker_task=task_reader)
    new_version_body = github.published[-1][2]
    assert "#### Jira card: DRIFT-41, version 2" in new_version_body
    assert "Checked 2 requirements of version 2, accepted by the PM." in new_version_body
    assert "Version 2: 1 requirement waiting for a decision" in new_version_body
    assert "- New REQ-003: Gift cards get no discount." in new_version_body


def test_an_invented_quote_can_be_rejected_but_never_accepted_or_checked(connection, tmp_path):
    github = make_github()
    llm_client = FakeLLMClient(ANSWER_WITH_AN_INVENTED_QUOTE)
    storage = make_postgres_storage(connection, tmp_path)

    # 1. Accept all: the two real requirements are checked, the invented one is only listed.
    run_event(
        github,
        llm_client,
        tmp_path,
        storage=storage,
    )
    run_event(
        github,
        llm_client,
        tmp_path,
        storage=storage,
        event=make_comment_event(body=f"/drift approve {PRD_PATH}"),
    )
    accepted_body = github.published[-1][2]
    assert "Accepted REQ-001, REQ-002" in accepted_body
    assert "Checked 2 requirements of version 1, accepted by the PM." in accepted_body
    assert "- REQ-003: Refunds take 3 days." in accepted_body
    assert "Refunds" not in llm_client.prompts[-1]

    # 2. Accept it by its id: refused.
    run_event(
        github,
        llm_client,
        tmp_path,
        storage=storage,
        event=make_comment_event(body=f"/drift approve {PRD_PATH} REQ-003"),
    )
    assert "Nothing decided:" in github.published[-1][2]
    assert "cannot accept REQ-003" in github.published[-1][2]

    # 3. Reject it: it is not listed any more.
    run_event(
        github,
        llm_client,
        tmp_path,
        storage=storage,
        event=make_comment_event(body=f"/drift reject {PRD_PATH} REQ-003"),
    )
    rejected_body = github.published[-1][2]
    assert "Marked REQ-003" in rejected_body
    assert "Quote not in the PRD" not in rejected_body
