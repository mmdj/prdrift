"""A PR whose branch starts with a Jira key is checked against that card (PRD F-05, F-06, R-17).

The whole path from a GitHub event to the PR comment, with fakes only: Jira is a fake reader of
tasks, never the real site.
"""

from dataclasses import replace

import pytest

from prdrift.application.snapshot_store import DocumentKey
from prdrift.application.task_documents import TaskNotFoundError, TrackerError, TrackerTask
from prdrift.domain.pull_request_comment import TASK_SOURCE_NOTE
from tests.fakes import FakeEmbedder, FakeLLMClient
from tests.unit.test_process_pull_request_event import (
    CONFIG_PATH,
    FULL_ANSWER,
    PRD_PATH,
    DecisionStore,
    RecordingRunHistory,
    make_code_change,
    make_comment_event,
    make_embedding_storage,
    make_file_storage,
    make_github,
    run_event,
)

CARD_KEY = "DRIFT-41"
CARD_DOCUMENT = "jira:DRIFT-41"
CARD_BRANCH = "DRIFT-41-check-pr-against-card"
JIRA_LINE = "jira:\n  project: DRIFT\n"
# The usual prd: entry plus the Jira project: a branch with a key must use the card only.
CONFIG_WITH_JIRA = f"documents:\n  - prd: {PRD_PATH}\n    paths: ['src/**']\n{JIRA_LINE}"
CONFIG_WITHOUT_JIRA = f"documents:\n  - prd: {PRD_PATH}\n    paths: ['src/**']\n"


def make_text_block(block_type, text, **attributes):
    block = {"type": block_type, "content": [{"type": "text", "text": text}]}
    if attributes:
        block["attrs"] = attributes
    return block


def make_card(
    done_when_lines=("Orders of 100 or more get 10% off.", "The discount is capped at 50."),
):
    """Return a card in our template; its "Done when" holds the sentences FULL_ANSWER quotes."""
    blocks = [make_text_block("paragraph", "Why: the discount rules change.")]
    if done_when_lines is not None:
        blocks.append(make_text_block("heading", "Done when", level=2))
        blocks.extend(make_text_block("paragraph", line) for line in done_when_lines)
    blocks.append(make_text_block("heading", "Implementation notes", level=2))
    blocks.append(make_text_block("paragraph", "Prompt for the assistant, not a requirement."))
    return TrackerTask(
        key=CARD_KEY,
        summary="Discount rules",
        description={"type": "doc", "version": 1, "content": blocks},
    )


class FakeTaskReader:
    """Stands in for Jira: returns the card, or raises the given error; records every key.

    TaskReader is a Callable type, not a class, so this fake matches it by its __call__.
    """

    def __init__(self, task: TrackerTask | None = None, error: Exception | None = None) -> None:
        self.task = task or make_card()
        self.error = error
        self.keys: list[str] = []

    def __call__(self, key: str) -> TrackerTask:
        self.keys.append(key)
        if self.error is not None:
            raise self.error
        return self.task


def make_branch_github(config_text=CONFIG_WITH_JIRA, branch=CARD_BRANCH):
    code_change = make_code_change().model_copy(update={"head_ref": branch})
    return make_github(config_text=config_text, code_change=code_change)


def make_decision_storage(tmp_path):
    data_dir = tmp_path / "data"
    store = DecisionStore(data_dir)
    return store, replace(make_file_storage(data_dir), snapshot_store=store)


@pytest.fixture
def llm_client() -> FakeLLMClient:
    return FakeLLMClient(FULL_ANSWER)


def test_branch_with_a_key_checks_the_pr_against_its_card_only(tmp_path, llm_client):
    github = make_branch_github()
    task_reader = FakeTaskReader()

    run_event(github, llm_client, tmp_path, read_tracker_task=task_reader)

    body = github.published[0][2]
    assert "#### Jira card: DRIFT-41" in body
    assert TASK_SOURCE_NOTE in body
    assert "| REQ-001 | DONE | The discount is applied." in body
    # The prd: entry is the fallback for a branch without a key: not read, not checked, but
    # named, so a reviewer sees that a key in the branch switched it off (R-17).
    assert "#### PRD:" not in body
    assert (
        "Not checked in this pull request, because the branch links Jira card DRIFT-41: "
        f"{PRD_PATH} (linked by paths in .prdrift.yml)"
    ) in body
    assert [path for _, path, _ in github.file_requests] == [CONFIG_PATH]
    assert task_reader.keys == [CARD_KEY]
    # One extraction of the card and one check.
    assert llm_client.call_count == 2


def test_only_the_done_when_section_reaches_the_extraction(tmp_path, llm_client):
    run_event(make_branch_github(), llm_client, tmp_path, read_tracker_task=FakeTaskReader())

    extraction_prompt = llm_client.prompts[0]
    assert "Orders of 100 or more get 10% off." in extraction_prompt
    assert "Prompt for the assistant" not in extraction_prompt
    assert "Why: the discount rules change." not in extraction_prompt


def test_card_is_stored_as_the_document_jira_key_with_its_version(tmp_path, llm_client):
    github = make_branch_github()
    store, storage = make_decision_storage(tmp_path)

    run_event(github, llm_client, tmp_path, storage=storage, read_tracker_task=FakeTaskReader())

    assert store.saved_documents == [DocumentKey(name=CARD_DOCUMENT)]
    body = github.published[0][2]
    # The reviewer sees which card and which version were used (R-17).
    assert "#### Jira card: DRIFT-41, version 1" in body
    assert "Not checked: no requirement of this document is accepted yet." in body
    assert "**/drift approve jira:DRIFT-41**" in body
    # Only the extraction: nothing is accepted, so nothing is checked.
    assert llm_client.call_count == 1


def test_approve_of_the_branch_card_is_stored_and_the_card_is_checked(tmp_path, llm_client):
    github = make_branch_github()
    store, storage = make_decision_storage(tmp_path)
    task_reader = FakeTaskReader()
    run_event(github, llm_client, tmp_path, storage=storage, read_tracker_task=task_reader)

    run_event(
        github,
        llm_client,
        tmp_path,
        storage=storage,
        event=make_comment_event(body=f"/drift approve {CARD_DOCUMENT}"),
        read_tracker_task=task_reader,
    )

    assert [decision[:3] for decision in store.saved_decisions] == [
        (DocumentKey(name=CARD_DOCUMENT), "REQ-001", "accepted"),
        (DocumentKey(name=CARD_DOCUMENT), "REQ-002", "accepted"),
    ]
    body = github.published[-1][2]
    assert "Accepted REQ-001, REQ-002 of jira:DRIFT-41 version 1" in body
    assert "Checked 2 requirements of version 1, accepted by the PM." in body
    # The card is read again on every run: a changed card must become a new version.
    assert task_reader.keys == [CARD_KEY, CARD_KEY]


def test_approve_of_another_card_is_refused(tmp_path, llm_client):
    github = make_branch_github()
    store, storage = make_decision_storage(tmp_path)

    run_event(
        github,
        llm_client,
        tmp_path,
        storage=storage,
        event=make_comment_event(body="/drift approve jira:DRIFT-40"),
        read_tracker_task=FakeTaskReader(),
    )

    body = github.published[0][2]
    assert "Nothing decided: jira:DRIFT-40: no documents entry of .prdrift.yml names it" in body
    assert "not the Jira card of this branch" in body
    assert store.saved_decisions == []


def test_approve_before_the_card_was_read_says_to_check_first(tmp_path, llm_client):
    github = make_branch_github()
    _, storage = make_decision_storage(tmp_path)

    run_event(
        github,
        llm_client,
        tmp_path,
        storage=storage,
        event=make_comment_event(body=f"/drift approve {CARD_DOCUMENT}"),
        read_tracker_task=FakeTaskReader(),
    )

    body = github.published[0][2]
    assert "Nothing decided: jira:DRIFT-41: the card is not read yet" in body
    # The same run reads the card, so the list to decide on is shown right away.
    assert "Version 1: 2 requirements waiting for a decision" in body


def test_without_jira_in_the_config_a_key_in_the_branch_calls_no_jira(tmp_path, llm_client):
    github = make_branch_github(config_text=CONFIG_WITHOUT_JIRA)
    task_reader = FakeTaskReader()

    run_event(github, llm_client, tmp_path, read_tracker_task=task_reader)

    assert task_reader.keys == []
    assert "#### PRD: docs/pricing.md" in github.published[0][2]


@pytest.mark.parametrize("branch", ["feature/discounts", "OTHER-5-fix", "DRIFT-41x-fix"])
def test_branch_without_a_key_of_the_project_uses_the_documents(tmp_path, llm_client, branch):
    github = make_branch_github(branch=branch)
    task_reader = FakeTaskReader()

    run_event(github, llm_client, tmp_path, read_tracker_task=task_reader)

    assert task_reader.keys == []
    body = github.published[0][2]
    assert "#### PRD: docs/pricing.md" in body
    assert "Jira card" not in body


def test_config_with_only_jira_checks_a_branch_with_a_key(tmp_path, llm_client):
    github = make_branch_github(config_text=JIRA_LINE)

    run_event(github, llm_client, tmp_path, read_tracker_task=FakeTaskReader())

    body = github.published[0][2]
    assert "#### Jira card: DRIFT-41" in body
    # No documents entry, so nothing was left out.
    assert "Not checked in this pull request" not in body


def test_documents_whose_paths_the_pr_does_not_touch_are_not_named(tmp_path, llm_client):
    config_text = f"documents:\n  - prd: {PRD_PATH}\n    paths: ['docs/**']\n{JIRA_LINE}"
    github = make_branch_github(config_text=config_text)

    run_event(github, llm_client, tmp_path, read_tracker_task=FakeTaskReader())

    # The PR changes src/ only: the PRD would not be checked without the card either.
    assert "Not checked in this pull request" not in github.published[0][2]


def test_drift_check_comment_on_a_card_branch_checks_the_card(tmp_path, llm_client):
    github = make_branch_github()
    task_reader = FakeTaskReader()

    run_event(
        github,
        llm_client,
        tmp_path,
        event=make_comment_event(body="/drift check"),
        read_tracker_task=task_reader,
    )

    body = github.published[0][2]
    assert "#### Jira card: DRIFT-41" in body
    assert "#### PRD:" not in body
    assert task_reader.keys == [CARD_KEY]


def test_config_with_only_jira_and_a_branch_without_a_key_publishes_nothing(tmp_path, llm_client):
    github = make_branch_github(config_text=JIRA_LINE, branch="feature/discounts")
    task_reader = FakeTaskReader()

    run_event(github, llm_client, tmp_path, read_tracker_task=task_reader)

    assert github.published == []
    assert task_reader.keys == []
    assert llm_client.call_count == 0


def test_card_not_found_is_said_in_the_pr_with_no_llm_call(tmp_path, llm_client):
    github = make_branch_github()
    task_reader = FakeTaskReader(
        error=TaskNotFoundError(
            "card DRIFT-41 not found in Jira (404), or the account cannot see it"
        )
    )

    run_event(github, llm_client, tmp_path, read_tracker_task=task_reader)

    body = github.published[0][2]
    assert "check not run" in body
    assert "card DRIFT-41 not found in Jira (404)" in body
    assert llm_client.call_count == 0


def test_jira_failure_keeps_the_last_comment_and_fails_the_run(tmp_path, llm_client):
    github = make_branch_github()
    run_history = RecordingRunHistory()
    storage = replace(make_file_storage(tmp_path), run_history=run_history)
    run_event(github, llm_client, tmp_path, storage=storage, read_tracker_task=FakeTaskReader())
    first_comment = github.published[0][2]
    # A new push while Jira does not answer.
    github.code_change = github.code_change.model_copy(update={"head_sha": "c" * 40})
    calls_after_first_run = llm_client.call_count
    task_reader = FakeTaskReader(
        error=TrackerError("Jira did not answer in 20 s for card DRIFT-41; try again later")
    )

    run_event(github, llm_client, tmp_path, storage=storage, read_tracker_task=task_reader)

    # Jira being down is not the PR's fault: the good comment stays and nothing is added to it.
    assert len(github.published) == 1
    assert github.published[0][2] == first_comment
    assert github.created_comment_count == 1
    assert llm_client.call_count == calls_after_first_run
    # "failed", not "problem_comment": the delivery can be sent again once Jira answers.
    assert [run.outcome for _, run in run_history.runs] == ["published", "failed"]
    assert run_history.runs[1][1].error_type == "TrackerError"


def test_decision_while_jira_is_down_is_answered_without_jira_text(tmp_path, llm_client):
    github = make_branch_github()
    store, storage = make_decision_storage(tmp_path)
    run_event(github, llm_client, tmp_path, storage=storage, read_tracker_task=FakeTaskReader())
    calls_after_first_run = llm_client.call_count
    task_reader = FakeTaskReader(
        error=TrackerError(
            "cannot reach Jira at https://example.atlassian.net (ConnectError): check the network"
        )
    )

    run_event(
        github,
        llm_client,
        tmp_path,
        storage=storage,
        event=make_comment_event(body=f"/drift approve {CARD_DOCUMENT}"),
        read_tracker_task=task_reader,
    )

    # The decision is stored before the card is read, so the person must hear that it counts.
    assert [decision[2] for decision in store.saved_decisions] == ["accepted", "accepted"]
    body = github.published[-1][2]
    assert "check not run" in body
    assert "Accepted REQ-001, REQ-002 of jira:DRIFT-41" in body
    assert "the Jira card of this branch could not be read (Jira did not answer)" in body
    # Our own text only: Jira's message may name the site address.
    assert "atlassian.net" not in body
    assert llm_client.call_count == calls_after_first_run


def test_card_without_done_when_is_said_in_the_pr_with_no_llm_call(tmp_path, llm_client):
    github = make_branch_github()
    task_reader = FakeTaskReader(task=make_card(done_when_lines=None))

    run_event(github, llm_client, tmp_path, read_tracker_task=task_reader)

    body = github.published[0][2]
    assert "check not run" in body
    assert "card DRIFT-41 has no 'Done when' section" in body
    assert llm_client.call_count == 0


def test_server_without_a_jira_login_says_so_in_the_pr(tmp_path, llm_client):
    github = make_branch_github()

    run_event(github, llm_client, tmp_path, read_tracker_task=None)

    body = github.published[0][2]
    assert "the branch links Jira card DRIFT-41, but this PRDrift server has no Jira login" in body
    assert llm_client.call_count == 0


def test_unchanged_card_is_not_extracted_again_on_the_next_push(tmp_path, llm_client):
    github = make_branch_github()
    task_reader = FakeTaskReader()
    run_event(github, llm_client, tmp_path, read_tracker_task=task_reader)
    calls_after_first_run = llm_client.call_count
    # A new push: another diff, the same card.
    github.code_change = github.code_change.model_copy(
        update={"diff": github.code_change.diff + "+    # cap at 50\n", "head_sha": "c" * 40}
    )

    run_event(github, llm_client, tmp_path, read_tracker_task=task_reader)

    # Only the check of the new diff: the card's requirements are reused.
    assert llm_client.call_count == calls_after_first_run + 1


def test_a_jira_card_is_embedded_too(tmp_path):
    embedder = FakeEmbedder()
    storage = make_embedding_storage(tmp_path, embedder)

    run_event(
        make_branch_github(),
        FakeLLMClient(FULL_ANSWER),
        tmp_path,
        storage=storage,
        read_tracker_task=FakeTaskReader(),
    )

    [[section_text]] = embedder.calls
    assert section_text.startswith("Done when\n\n")
