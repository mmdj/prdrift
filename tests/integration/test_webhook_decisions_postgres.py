"""The webhook path with PostgresSnapshotStore: a prd: file is extracted, decided on, checked.

The unit tests use a fake store; this test proves that the webhook and the real store agree on
document keys, versions and decisions (review of DRIFT-15).
"""

from dataclasses import replace

from prdrift.adapters.storage.postgres import PostgresSnapshotStore
from tests.fakes import FakeLLMClient
from tests.unit.test_process_pull_request_event import (
    BASE_SHA,
    FULL_ANSWER,
    PRD_PATH,
    PRD_TEXT,
    make_comment_event,
    make_file_storage,
    make_github,
    run_event,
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
    assert "Not checked: no requirement of this PRD is accepted yet." in first_body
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
