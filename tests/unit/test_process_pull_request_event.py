"""The whole path from a GitHub event to the PR comment, with fakes only."""

import json
import logging
import threading
import time
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from prdrift.adapters.documents.snapshot_readers import SNAPSHOT_READERS
from prdrift.adapters.retrieval.tree_sitter_chunker import chunk_source_file
from prdrift.adapters.retrieval.voyage_embedder import (
    VOYAGE_VECTOR_SIZE,
    RequestPacer,
    VoyageEmbedder,
)
from prdrift.adapters.storage.local_files import (
    FileCheckCache,
    FilePullRequestCommentStore,
    LocalFileStore,
    get_check_cache_path,
)
from prdrift.adapters.storage.pull_request_locks import InProcessPullRequestLock
from prdrift.adapters.vcs.github import GitHubClient
from prdrift.application import accounting
from prdrift.application.accounting import (
    LEDGER_FILE_NAME,
    LOCAL_TENANT_ID,
    JsonLinesLedger,
    choose_entries_of_kind,
    read_ledger,
)
from prdrift.application.check_cache import make_check_cache_key
from prdrift.application.check_pr import MAX_DIFF_CHARACTERS, PROMPT_VERSION
from prdrift.application.diff_source import (
    CodeHostSetupError,
    CodeHostTemporaryError,
    DiffTooLargeError,
    UnusableFileError,
)
from prdrift.application.embedder import EmbeddingServiceError, SearchEmbedders
from prdrift.application.ingest_webhook import (
    WebhookStorage,
    process_pull_request_event,
)
from prdrift.application.llm_client import LLMAnswer, LLMProviderError
from prdrift.application.publisher import PullRequestComment, PullRequestCommentStore
from prdrift.application.pull_request_lock import PullRequestLockKey
from prdrift.application.retrieved_code import CodeSearchTools
from prdrift.application.run_history import PullRequestMerge, RunRecord
from prdrift.application.snapshot_store import (
    DecisionSource,
    DocumentKey,
    DocumentReviewState,
    RepositoryKey,
    RequirementSet,
    StoredRequirementSet,
)
from prdrift.application.storage_errors import StorageWriteError
from prdrift.application.webhook_events import IssueCommentEvent, PullRequestEvent
from prdrift.domain.cost import compute_cost_usd
from prdrift.domain.models import (
    CodeChange,
    Decision,
    Requirement,
    RequirementDecision,
    Snapshot,
)
from prdrift.domain.pull_request_comment import PULL_REQUEST_COMMENT_MARKER
from tests.fakes import (
    ClosingFakeEmbedder,
    FakeEmbedder,
    FakeGitHubClient,
    FakeLLMClient,
    InMemorySearchQueryCache,
    UnusedRunHistory,
    make_requirement,
)

REPOSITORY = "octo-org/shop"
REPOSITORY_ID = 1296269
NUMBER = 7
BASE_SHA = "b" * 40
HEAD_SHA = "a" * 40
RUN_ID = "run-123"
REPOSITORY_KEY = RepositoryKey(host="github", external_id=REPOSITORY_ID, full_name=REPOSITORY)
CONFIG_PATH = ".prdrift.yml"
PRD_PATH = "docs/pricing.md"
SECOND_PRD_PATH = "docs/checkout.md"
PRD_TEXT = "# Pricing\n\nOrders of 100 or more get 10% off.\n\nThe discount is capped at 50.\n"
# The fake model gives one answer for both PRDs, so both hold the sentences it quotes.
SECOND_PRD_TEXT = PRD_TEXT.replace("# Pricing", "# Checkout")
CONFIG_TEXT = f"documents:\n  - prd: {PRD_PATH}\n    paths: ['src/**']\n"
DIFF = (
    "diff --git a/src/pricing.py b/src/pricing.py\n"
    "--- a/src/pricing.py\n"
    "+++ b/src/pricing.py\n"
    "@@ -1 +1,2 @@\n"
    " def price(total):\n"
    "+    return total * 0.9\n"
)
EXTRACTION_ANSWER = {
    "requirements": [
        {
            "text": "Orders of 100 or more get 10% off.",
            "quote": "Orders of 100 or more get 10% off.",
            "category": "functional",
        },
        {
            "text": "The discount is capped at 50.",
            "quote": "The discount is capped at 50.",
            "category": "limit",
        },
    ]
}
CHECK_ANSWER = {
    "statuses": [
        {
            "req_id": "REQ-001",
            "status": "DONE",
            "reason": "The discount is applied.",
            "diff_quote": "return total * 0.9",
        },
        {"req_id": "REQ-002", "status": "MISSING", "reason": "No cap in the changed code."},
    ],
    "undocumented_behaviour": [],
}
# FakeLLMClient has one answer for every call. Each step reads only its own fields from this one
# (pydantic ignores the others), so one fake serves both the extraction and the check.
FULL_ANSWER = json.dumps(EXTRACTION_ANSWER | CHECK_ANSWER)


def make_pull_request_event(draft=False):
    return PullRequestEvent.model_validate(
        {
            "action": "synchronize",
            "repository": {"id": REPOSITORY_ID, "full_name": REPOSITORY},
            "pull_request": {
                "number": NUMBER,
                "draft": draft,
                "head": {"sha": HEAD_SHA},
                "base": {"ref": "main", "sha": BASE_SHA},
            },
        }
    )


def make_comment_event(author_association="MEMBER", body="/drift check"):
    return IssueCommentEvent.model_validate(
        {
            "action": "created",
            "repository": {"id": REPOSITORY_ID, "full_name": REPOSITORY},
            "issue": {"number": NUMBER, "pull_request": {"url": "https://x"}},
            "comment": {
                "body": body,
                "author_association": author_association,
                "user": {"login": "pm-alice"},
            },
        }
    )


def make_code_change(diff=DIFF, changed_files=("src/pricing.py",)):
    return CodeChange(
        base_ref="main",
        head_ref="feature",
        head_sha=HEAD_SHA,
        changed_files=changed_files,
        diff=diff,
    )


def make_github(config_text=CONFIG_TEXT, **fields):
    files = {(PRD_PATH, BASE_SHA): PRD_TEXT, (SECOND_PRD_PATH, BASE_SHA): SECOND_PRD_TEXT}
    if config_text is not None:
        files[(CONFIG_PATH, BASE_SHA)] = config_text
    fields.setdefault("code_change", make_code_change())
    # The base branch did not move, unless a test gives another commit.
    fields.setdefault("base_branch_head_sha", BASE_SHA)
    return FakeGitHubClient(files=files, **fields)


def make_search_embedders():
    return SearchEmbedders(query_embedder=FakeEmbedder(), passage_embedder=FakeEmbedder())


def chunk_file_for_search(path, text, max_search_text_bytes):
    return chunk_source_file(path, text, max_search_text_bytes=max_search_text_bytes)


def make_code_search_tools(make_embedders=make_search_embedders, cache=None):
    return CodeSearchTools(
        search_query_cache=cache if cache is not None else InMemorySearchQueryCache(),
        make_search_embedders=make_embedders,
        chunk_file=chunk_file_for_search,
        chunks_per_requirement=20,
    )


def make_file_storage(data_dir):
    local_store = LocalFileStore(data_dir)
    return WebhookStorage(
        snapshot_store=local_store,
        snapshot_readers=SNAPSHOT_READERS,
        save_source_document=local_store.save_source_document,
        check_cache=FileCheckCache(data_dir),
        ledger=JsonLinesLedger(data_dir / LEDGER_FILE_NAME),
        pull_request_comments=FilePullRequestCommentStore(data_dir),
        pull_request_lock=InProcessPullRequestLock(),
        # File storage keeps no run history.
        run_history=None,
        code_search=make_code_search_tools(),
    )


def run_event(github, llm_client, data_dir, event=None, run_id=RUN_ID, storage=None, **options):
    if event is None:
        event = make_pull_request_event()
    if storage is None:
        storage = make_file_storage(data_dir)
    return process_pull_request_event(
        event,
        github,
        github,
        github.get_file_text,
        llm_client,
        storage,
        run_id=run_id,
        **options,
    )


@pytest.fixture
def llm_client() -> FakeLLMClient:
    return FakeLLMClient(FULL_ANSWER)


def test_full_path_publishes_one_comment(tmp_path, llm_client):
    github = make_github()

    run_event(github, llm_client, tmp_path)

    assert len(github.published) == 1
    repository, number, body = github.published[0]
    assert (repository, number) == (REPOSITORY, NUMBER)
    assert body.startswith(PULL_REQUEST_COMMENT_MARKER)
    assert "#### PRD: docs/pricing.md" in body
    assert "| REQ-001 | DONE | The discount is applied. | return total \\* 0.9 |" in body
    assert f"run `{RUN_ID}`" in body
    assert "ollama/fake-model" in body
    # One extraction and one check.
    assert llm_client.call_count == 2


def test_missing_requirement_leaves_the_table_for_its_open_section(tmp_path, llm_client):
    github = make_github()

    run_event(github, llm_client, tmp_path)

    body = github.published[0][2]
    assert "| REQ-002 |" not in body
    assert "- REQ-002: No cap in the changed code." in body
    assert "forgotten or planned for a later PR" in body


def test_settings_and_prd_are_read_at_the_base_commit(tmp_path, llm_client):
    github = make_github()

    run_event(github, llm_client, tmp_path)

    assert github.file_requests == [
        (REPOSITORY, CONFIG_PATH, BASE_SHA),
        (REPOSITORY, PRD_PATH, BASE_SHA),
    ]


@pytest.mark.parametrize("event", [make_pull_request_event(), make_comment_event()])
def test_a_base_branch_that_moved_after_the_pr_was_opened_is_read_at_its_head(
    tmp_path, llm_client, event
):
    # The PR still names BASE_SHA, where the config links one PRD. Since then the base branch got
    # a config with two PRDs: both must come from its head, found with one request.
    moved_base_sha = "d" * 40
    github = make_github(base_branch_head_sha=moved_base_sha)
    github.files[(CONFIG_PATH, moved_base_sha)] = (
        f"documents:\n  - prd: {PRD_PATH}\n    paths: ['src/**']\n"
        f"  - prd: {SECOND_PRD_PATH}\n    paths: ['src/**']\n"
    )
    github.files[(PRD_PATH, moved_base_sha)] = PRD_TEXT
    github.files[(SECOND_PRD_PATH, moved_base_sha)] = PRD_TEXT

    run_history = run_with_history(github, llm_client, tmp_path, event=event)

    assert github.branch_requests == [(REPOSITORY, "main")]
    assert github.file_requests == [
        (REPOSITORY, CONFIG_PATH, moved_base_sha),
        (REPOSITORY, PRD_PATH, moved_base_sha),
        (REPOSITORY, SECOND_PRD_PATH, moved_base_sha),
    ]
    assert len(github.published) == 1
    [(_, run)] = run_history.runs
    assert (run.outcome, run.base_sha) == ("published", moved_base_sha)


@pytest.mark.parametrize("event", [make_pull_request_event(), make_comment_event()])
def test_a_failed_lookup_of_the_base_branch_fails_the_run_and_reads_nothing(
    tmp_path, llm_client, event
):
    # Never a check against the older base commit that the PR names.
    github = make_github(branch_error=CodeHostTemporaryError("GitHub failed; try again later"))

    run_history = run_with_history(github, llm_client, tmp_path, event=event)

    assert github.file_requests == []
    assert github.published == []
    assert llm_client.call_count == 0
    [(_, run)] = run_history.runs
    assert (run.outcome, run.error_type) == ("failed", "CodeHostTemporaryError")
    assert (run.base_sha, run.head_sha) == (None, HEAD_SHA)


def test_linked_prd_is_stored_under_sources(tmp_path, llm_client):
    run_event(make_github(), llm_client, tmp_path)

    stored_files = list((tmp_path / "sources").rglob("pricing.md"))
    assert len(stored_files) == 1
    assert stored_files[0].read_bytes().decode("utf-8") == PRD_TEXT


def test_every_call_of_the_run_shares_its_run_id_in_the_ledger(tmp_path, llm_client):
    run_event(make_github(), llm_client, tmp_path)

    entries = read_ledger(tmp_path / "ledger.jsonl")
    assert [entry.prompt_name for entry in entries] == ["extract_requirements", "check_pr"]
    assert {entry.run_id for entry in entries} == {RUN_ID}


def test_same_diff_in_a_new_event_is_a_cache_hit_with_no_llm_call(tmp_path, llm_client):
    github = make_github()
    run_event(github, llm_client, tmp_path)
    calls_after_first_run = llm_client.call_count

    run_event(github, llm_client, tmp_path)

    assert llm_client.call_count == calls_after_first_run
    # A hit still publishes: the comment is updated in place.
    assert len(github.published) == 2
    assert "| REQ-001 | DONE |" in github.published[1][2]


def test_a_run_with_no_llm_call_costs_zero_not_unknown(tmp_path, llm_client):
    github = make_github()
    run_event(github, llm_client, tmp_path)

    run_event(github, llm_client, tmp_path)

    assert "cost $0.0000" in github.published[1][2]


def test_a_run_on_a_free_provider_says_free_provider(tmp_path, llm_client):
    # The fake is a free provider ("ollama"); its ledger lines have no price.
    github = make_github()

    run_event(github, llm_client, tmp_path)

    footer = github.published[0][2].splitlines()[-1]
    assert "cost n/a (free provider)" in footer
    assert "cost unknown" not in footer


def fail_to_write(entry, ledger_path=None):
    """Stand in for append_ledger_entry when the disk is full."""
    raise OSError("disk full")


def test_a_free_run_with_lost_ledger_lines_still_says_free_provider(
    tmp_path, monkeypatch, llm_client
):
    # The footer sums the run's entries in memory, so a lost ledger line changes nothing.
    monkeypatch.setattr(accounting, "append_ledger_entry", fail_to_write)
    github = make_github()

    run_event(github, llm_client, tmp_path)

    footer = github.published[0][2].splitlines()[-1]
    assert "cost n/a (free provider)" in footer
    assert "cost unknown" not in footer


def make_paid_client(
    input_tokens: int | None = 1000,
    output_tokens: int | None = 100,
    answer_text: str = FULL_ANSWER,
):
    """Return a fake on a paid model: every call costs the same."""
    return FakeLLMClient(
        answer_text,
        provider="anthropic",
        model="claude-opus-5-5",
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )


def compute_one_paid_call_cost() -> float:
    """Return the price of one call with 1000 input and 100 output tokens of claude-opus-5-5."""
    cost_usd = compute_cost_usd("anthropic", "claude-opus-5-5", 1000, 100)
    assert cost_usd is not None, "the price table has no claude-opus-5-5"
    return cost_usd


# One extraction and one check, each with 1000 input and 100 output tokens.
PAID_RUN_COST = 2 * compute_one_paid_call_cost()


def test_a_paid_run_with_lost_ledger_lines_still_shows_its_full_cost(tmp_path, monkeypatch):
    monkeypatch.setattr(accounting, "append_ledger_entry", fail_to_write)
    github = make_github()

    run_event(github, make_paid_client(), tmp_path)

    assert f"cost ${PAID_RUN_COST:.4f}" in github.published[0][2].splitlines()[-1]


def test_a_paid_run_that_loses_one_of_two_lines_still_shows_its_full_cost(tmp_path, monkeypatch):
    # Summing the ledger file would show half the price here, as if it were exact.
    write_ledger_line = accounting.append_ledger_entry

    def fail_for_the_check_call(entry, ledger_path=None):
        if entry.prompt_name == "check_pr":
            raise OSError("disk full")
        write_ledger_line(entry, ledger_path)

    monkeypatch.setattr(accounting, "append_ledger_entry", fail_for_the_check_call)
    github = make_github()

    run_event(github, make_paid_client(), tmp_path)

    assert len(read_ledger(tmp_path / "ledger.jsonl")) == 1
    assert f"cost ${PAID_RUN_COST:.4f}" in github.published[0][2].splitlines()[-1]


def test_a_paid_run_shows_the_same_cost_as_its_ledger_lines(tmp_path):
    github = make_github()

    run_event(github, make_paid_client(), tmp_path)

    ledger_entries = read_ledger(tmp_path / "ledger.jsonl")
    assert all(entry.cost_usd is not None for entry in ledger_entries)
    ledger_cost = sum(entry.cost_usd or 0.0 for entry in ledger_entries)
    assert f"cost ${ledger_cost:.4f}" in github.published[0][2].splitlines()[-1]


def test_a_paid_call_without_token_counts_says_cost_unknown(tmp_path):
    github = make_github()

    run_event(github, make_paid_client(input_tokens=None, output_tokens=None), tmp_path)

    assert "cost unknown" in github.published[0][2].splitlines()[-1]


def test_new_prompt_version_is_a_cache_miss(tmp_path, llm_client):
    github = make_github()
    run_event(github, llm_client, tmp_path, check_prompt_version="v1")
    calls_after_first_run = llm_client.call_count

    run_event(github, llm_client, tmp_path, check_prompt_version="v2")

    # The requirements are reused; only the check is made again.
    assert llm_client.call_count == calls_after_first_run + 1


def test_new_diff_is_a_cache_miss(tmp_path, llm_client):
    run_event(make_github(), llm_client, tmp_path)
    calls_after_first_run = llm_client.call_count

    run_event(
        make_github(code_change=make_code_change(diff=DIFF + "+# one more line\n")),
        llm_client,
        tmp_path,
    )

    assert llm_client.call_count == calls_after_first_run + 1


@pytest.mark.parametrize(
    "changed_part",
    [
        "tenant",
        "content",
        "requirement id",
        "requirement text",
        "diff",
        "extraction prompt",
        "check prompt",
        "provider",
        "model",
    ],
)
def test_every_part_of_the_cache_key_changes_the_key(changed_part):
    parts: dict[str, Any] = {
        "tenant_id": "local",
        "content_hash": "c" * 64,
        "requirements": [make_requirement("REQ-001", quote="a")],
        "diff": DIFF,
        "extraction_prompt_version": "v5",
        "check_prompt_version": "v2",
        "provider": "groq",
        "model": "llama",
    }
    first_key = make_check_cache_key(**parts)
    if changed_part == "tenant":
        parts["tenant_id"] = "another-company"
    elif changed_part == "requirement id":
        # The same requirement under a carried-over id, as Postgres gives it.
        parts["requirements"] = [make_requirement("REQ-007", quote="a")]
    elif changed_part == "requirement text":
        parts["requirements"] = [make_requirement("REQ-001", quote="a", text="Another reading.")]
    else:
        field_name = {
            "content": "content_hash",
            "diff": "diff",
            "extraction prompt": "extraction_prompt_version",
            "check prompt": "check_prompt_version",
            "provider": "provider",
            "model": "model",
        }[changed_part]
        parts[field_name] = "changed"

    assert make_check_cache_key(**parts).cache_key != first_key.cache_key


def test_new_extraction_prompt_version_is_a_cache_miss(tmp_path, llm_client, monkeypatch):
    github = make_github()
    run_event(github, llm_client, tmp_path)
    calls_after_first_run = llm_client.call_count

    monkeypatch.setattr("prdrift.application.ingest_webhook.EXTRACTION_PROMPT_VERSION", "v4")
    run_event(github, llm_client, tmp_path)

    # A new extraction, and a new check against its requirements.
    assert llm_client.call_count == calls_after_first_run + 2
    assert len(list((tmp_path / "check_cache").glob("*.json"))) == 2


def test_damaged_cache_file_is_logged_and_the_check_runs_again(tmp_path, llm_client, caplog):
    github = make_github()
    run_event(github, llm_client, tmp_path)
    calls_after_first_run = llm_client.call_count
    for cache_file in (tmp_path / "check_cache").glob("*.json"):
        cache_file.write_text("{ not json", encoding="utf-8")

    run_event(github, llm_client, tmp_path)

    assert llm_client.call_count == calls_after_first_run + 1
    assert len(github.published) == 2
    assert "ignored a damaged check cache file" in caplog.text


def test_failed_cache_write_still_publishes_the_paid_result(tmp_path, llm_client):
    class FullDiskCache(FileCheckCache):
        def save_check_result(self, tenant_id, key, check_result):
            raise StorageWriteError("disk full")

    storage = replace(make_file_storage(tmp_path), check_cache=FullDiskCache(tmp_path))
    github = make_github()

    run_event(github, llm_client, tmp_path, storage=storage)

    assert len(github.published) == 1


def test_no_linked_document_publishes_nothing(tmp_path, llm_client):
    github = make_github(code_change=make_code_change(changed_files=("README.md",)))

    run_event(github, llm_client, tmp_path)

    assert github.published == []
    assert llm_client.call_count == 0


def test_repository_without_a_config_publishes_nothing_and_reads_no_diff(tmp_path, llm_client):
    github = make_github(config_text=None)

    run_event(github, llm_client, tmp_path)

    assert github.published == []
    assert github.change_requests == []
    assert llm_client.call_count == 0


def assert_nothing_was_read(github):
    """Check that the run stopped before any request to GitHub."""
    assert github.refs_requests == []
    assert github.branch_requests == []
    assert github.file_requests == []
    assert github.change_requests == []
    assert github.file_list_requests == []


def test_draft_does_nothing_at_all(tmp_path, llm_client):
    github = make_github()

    run_event(github, llm_client, tmp_path, event=make_pull_request_event(draft=True))

    assert github.published == []
    assert_nothing_was_read(github)
    assert llm_client.call_count == 0


def test_draft_with_a_broken_config_stays_silent(tmp_path, llm_client):
    github = make_github(config_text="documents: [")

    run_event(github, llm_client, tmp_path, event=make_pull_request_event(draft=True))

    assert github.published == []


def test_trigger_switched_off_in_the_config_publishes_nothing(tmp_path, llm_client):
    github = make_github(config_text=CONFIG_TEXT + "triggers:\n  on_pull_request: false\n")

    run_event(github, llm_client, tmp_path)

    assert github.published == []
    assert llm_client.call_count == 0


def test_comment_command_reads_the_settings_at_the_head_of_the_base_branch(tmp_path, llm_client):
    github = make_github()

    run_event(github, llm_client, tmp_path, event=make_comment_event())

    assert (REPOSITORY, CONFIG_PATH, BASE_SHA) in github.file_requests
    # One read of the PR, even though the comment needs it before the config.
    assert github.change_requests == [(REPOSITORY, NUMBER)]
    assert len(github.published) == 1


def test_comment_command_from_a_stranger_does_nothing(tmp_path, llm_client):
    github = make_github()

    run_event(github, llm_client, tmp_path, event=make_comment_event("NONE"))

    assert github.published == []
    assert_nothing_was_read(github)
    assert llm_client.call_count == 0


def test_several_linked_prds_give_one_comment_with_a_section_each(tmp_path, llm_client):
    config_text = (
        f"documents:\n  - prd: {PRD_PATH}\n    paths: ['src/**']\n"
        f"  - prd: {SECOND_PRD_PATH}\n    paths: ['src/**']\n"
    )
    github = make_github(config_text=config_text)

    run_event(github, llm_client, tmp_path)

    assert len(github.published) == 1
    body = github.published[0][2]
    assert "#### PRD: docs/pricing.md" in body
    assert "#### PRD: docs/checkout.md" in body


@pytest.mark.parametrize("is_missing", [False, True], ids=["unusable", "missing"])
def test_a_bad_second_prd_file_stops_the_run_before_any_llm_call(tmp_path, llm_client, is_missing):
    config_text = (
        f"documents:\n  - prd: {PRD_PATH}\n    paths: ['src/**']\n"
        f"  - prd: {SECOND_PRD_PATH}\n    paths: ['src/**']\n"
    )
    unusable_error = UnusableFileError(f"{SECOND_PRD_PATH} in {REPOSITORY} is not a file")
    github = make_github(
        config_text=config_text, file_errors={(SECOND_PRD_PATH, BASE_SHA): unusable_error}
    )
    if is_missing:
        github.file_errors = {}
        del github.files[(SECOND_PRD_PATH, BASE_SHA)]

    run_event(github, llm_client, tmp_path)

    [(_, _, body)] = github.published
    assert "check not run" in body
    assert SECOND_PRD_PATH in body
    # The first PRD is fine, but it is not extracted or checked: the comment would drop that work.
    assert llm_client.call_count == 0


def test_failure_on_the_second_prd_publishes_nothing_at_all(tmp_path, llm_client, caplog):
    config_text = (
        f"documents:\n  - prd: {PRD_PATH}\n    paths: ['src/**']\n"
        f"  - prd: {SECOND_PRD_PATH}\n    paths: ['src/**']\n"
    )
    github = make_github(config_text=config_text)
    # A sensible answer for the first PRD only: the second check gets a broken one.
    answers = iter([FULL_ANSWER, FULL_ANSWER, FULL_ANSWER, "not json"])
    original_ask = llm_client.ask_for_json

    def ask_with_changing_answers(prompt, json_schema):
        llm_client.answer_text = next(answers)
        return original_ask(prompt, json_schema)

    llm_client.ask_for_json = ask_with_changing_answers

    run_event(github, llm_client, tmp_path)

    assert github.published == []
    assert "failed, no result published" in caplog.text


def test_error_in_check_pr_publishes_nothing_and_logs_an_error(tmp_path, caplog):
    # A valid extraction and an invalid check: the error comes from check_pr, not from ingest.
    llm_client = FakeLLMClient(json.dumps(EXTRACTION_ANSWER))
    github = make_github()

    run_event(github, llm_client, tmp_path)

    assert github.published == []
    assert llm_client.call_count == 2
    errors = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert len(errors) == 1
    assert RUN_ID in errors[0].getMessage()
    assert f"{REPOSITORY}#{NUMBER}" in errors[0].getMessage()
    assert errors[0].exc_info is not None


def test_failed_check_is_not_cached(tmp_path):
    github = make_github()

    run_event(github, FakeLLMClient(json.dumps(EXTRACTION_ANSWER)), tmp_path)

    assert list((tmp_path / "check_cache").glob("*.json")) == []


def test_code_host_error_publishes_nothing_and_does_not_raise(tmp_path, llm_client, caplog):
    github = make_github(change_error=CodeHostTemporaryError("GitHub failed; try again later"))

    run_event(github, llm_client, tmp_path)

    assert github.published == []
    assert "failed, no result published" in caplog.text


def load_stored_comment(data_dir):
    return FilePullRequestCommentStore(data_dir).load_comment(
        LOCAL_TENANT_ID, REPOSITORY_KEY, NUMBER
    )


def test_the_published_comment_is_stored_and_given_to_the_next_run(tmp_path, llm_client):
    github = make_github()
    storage = make_file_storage(tmp_path)

    run_event(github, llm_client, tmp_path, storage=storage, run_id="run-1")
    first_comment = load_stored_comment(tmp_path)
    run_event(github, llm_client, tmp_path, storage=storage, run_id="run-2")

    # The first run had nothing stored and searched; the second gets the stored id, and the same
    # result (only the run id and the cost differ) updates that comment.
    assert github.stored_comments == [None, first_comment]
    assert github.created_comment_count == 1
    assert load_stored_comment(tmp_path) == first_comment


def test_a_new_head_stores_the_new_comment(tmp_path, llm_client):
    github = make_github()
    storage = make_file_storage(tmp_path)

    run_event(github, llm_client, tmp_path, storage=storage, run_id="run-1")
    first_comment = load_stored_comment(tmp_path)
    github.code_change = make_code_change().model_copy(update={"head_sha": "c" * 40})
    run_event(github, llm_client, tmp_path, storage=storage, run_id="run-2")

    # The commit in the footer changed, so the result counts as new: the fake made a new comment
    # (GitHubClient minimizes the old one), and the store follows it.
    assert github.created_comment_count == 2
    second_comment = load_stored_comment(tmp_path)
    assert second_comment is not None
    assert second_comment.comment_id != first_comment.comment_id


class BrokenCommentStore(PullRequestCommentStore):
    """A comment store whose writes fail, like a database that went away after the check."""

    def load_comment(
        self, tenant_id: str, repository: RepositoryKey, number: int
    ) -> PullRequestComment | None:
        return None

    def save_comment(
        self, tenant_id: str, repository: RepositoryKey, number: int, comment: PullRequestComment
    ) -> None:
        raise StorageWriteError("database is gone")


def test_a_comment_that_cannot_be_stored_is_logged_and_stays_published(
    tmp_path, llm_client, caplog
):
    github = make_github()
    storage = replace(make_file_storage(tmp_path), pull_request_comments=BrokenCommentStore())

    with caplog.at_level(logging.INFO):
        run_event(github, llm_client, tmp_path, storage=storage)

    assert len(github.published) == 1
    assert "could not store comment 1" in caplog.text
    assert "comment published" in caplog.text


class UnreadableCommentStore(BrokenCommentStore):
    """A comment store on a database that is down: reading fails too, not with our own error."""

    def load_comment(
        self, tenant_id: str, repository: RepositoryKey, number: int
    ) -> PullRequestComment | None:
        raise RuntimeError("connection refused")


def test_a_comment_whose_stored_id_cannot_be_read_is_still_published(tmp_path, llm_client, caplog):
    # The check is paid already, and the publisher can find our comment without the id.
    github = make_github()
    storage = replace(make_file_storage(tmp_path), pull_request_comments=UnreadableCommentStore())

    outcome = run_event(github, llm_client, tmp_path, storage=storage)

    assert outcome == "published"
    assert len(github.published) == 1
    assert github.stored_comments == [None]
    assert "could not load the stored comment" in caplog.text


def test_a_failed_publish_stores_no_comment(tmp_path, llm_client):
    github = make_github(publish_error=CodeHostTemporaryError("GitHub failed; try again later"))

    run_event(github, llm_client, tmp_path)

    assert load_stored_comment(tmp_path) is None


def test_publish_error_is_logged_and_does_not_raise(tmp_path, llm_client, caplog):
    github = make_github(publish_error=CodeHostTemporaryError("GitHub failed; try again later"))

    run_event(github, llm_client, tmp_path)

    assert "failed, no result published" in caplog.text


def test_broken_config_gives_a_comment_with_the_problem_and_no_llm_call(tmp_path, llm_client):
    github = make_github(config_text="documents:\n  - prd: docs/a.md\n    surprise: 1\n")

    run_event(github, llm_client, tmp_path)

    assert len(github.published) == 1
    body = github.published[0][2]
    assert body.startswith(PULL_REQUEST_COMMENT_MARKER)
    assert "check not run" in body
    assert ".prdrift.yml is not a valid PRDrift config" in body
    assert "surprise" in body
    assert github.change_requests == []
    assert llm_client.call_count == 0


def test_text_of_a_broken_config_cannot_mention_people(tmp_path, llm_client):
    github = make_github(config_text="documents:\n  - prd: '@alice/../x'\n    paths: ['a']\n")

    run_event(github, llm_client, tmp_path)

    assert "@alice" not in github.published[0][2]


def test_linked_prd_missing_at_the_base_commit_gives_a_comment(tmp_path, llm_client):
    config_text = "documents:\n  - prd: docs/new.md\n    paths: ['src/**']\n"
    github = make_github(config_text=config_text)

    run_event(github, llm_client, tmp_path)

    body = github.published[0][2]
    assert "docs/new.md" in body
    assert "not found in the base branch at commit" in body
    assert llm_client.call_count == 0


def test_linked_prd_that_is_not_markdown_gives_a_comment(tmp_path, llm_client):
    config_text = "documents:\n  - prd: docs/spec.docx\n    paths: ['src/**']\n"
    github = make_github(config_text=config_text)

    run_event(github, llm_client, tmp_path)

    assert "only Markdown PRDs" in github.published[0][2]
    assert llm_client.call_count == 0


# The messages GitHubClient.get_file_text() gives for a file that exists but cannot be used.
UNUSABLE_PRD_PROBLEMS = [
    f"{PRD_PATH} in {REPOSITORY}: 1000001 bytes, more than the limit of 1000000",
    f"{PRD_PATH} in {REPOSITORY} is not UTF-8 text",
    f"{PRD_PATH} in {REPOSITORY} is not a file",
]


@pytest.mark.parametrize("problem", UNUSABLE_PRD_PROBLEMS, ids=["too large", "not UTF-8", "folder"])
def test_unusable_linked_prd_gives_a_comment_and_no_llm_call(tmp_path, llm_client, problem):
    github = make_github(file_errors={(PRD_PATH, BASE_SHA): UnusableFileError(problem)})

    run_event(github, llm_client, tmp_path)

    [(_, _, body)] = github.published
    assert "check not run" in body
    # The text goes through make_list_item(), which escapes nothing in these messages.
    assert problem in body
    assert llm_client.call_count == 0


def test_unusable_config_file_gives_a_comment(tmp_path, llm_client):
    problem = f"{CONFIG_PATH} in {REPOSITORY} is not a file"
    github = make_github(file_errors={(CONFIG_PATH, BASE_SHA): UnusableFileError(problem)})

    run_event(github, llm_client, tmp_path)

    assert problem in github.published[0][2]
    assert llm_client.call_count == 0


@pytest.mark.parametrize(
    "error",
    [
        CodeHostTemporaryError("GitHub failed; try again later"),
        CodeHostSetupError("the token has no access to the repository"),
    ],
    ids=["temporary", "setup"],
)
def test_code_host_error_while_reading_the_prd_publishes_nothing(
    tmp_path, llm_client, caplog, error
):
    github = make_github(file_errors={(PRD_PATH, BASE_SHA): error})

    run_event(github, llm_client, tmp_path)

    assert github.published == []
    assert "failed, no result published" in caplog.text
    assert llm_client.call_count == 0


LOCK_FILE_SECTION = (
    "diff --git a/src/yarn.lock b/src/yarn.lock\n"
    "--- a/src/yarn.lock\n"
    "+++ b/src/yarn.lock\n"
    "@@ -1 +1 @@\n"
    "-left-pad@1.0.0\n"
    "+left-pad@1.3.0\n"
)


def test_diff_too_large_is_assembled_from_the_file_list_and_checked(tmp_path, llm_client):
    github = make_github(change_error=DiffTooLargeError("octo-org/shop#7: too large"))

    run_event(github, llm_client, tmp_path)

    assert github.file_list_requests == [(REPOSITORY, NUMBER)]
    assert "| REQ-001 | DONE |" in github.published[0][2]
    assert "return total * 0.9" in llm_client.prompts[-1]


def test_ignored_paths_read_the_file_list_not_the_whole_diff(tmp_path, llm_client):
    github = make_github(
        config_text=CONFIG_TEXT + "ignored_paths: ['src/generated/**']\n",
        code_change=make_code_change(
            diff=DIFF + LOCK_FILE_SECTION.replace("src/yarn.lock", "src/generated/model.py"),
            changed_files=("src/pricing.py", "src/generated/model.py"),
        ),
    )

    run_event(github, llm_client, tmp_path)

    assert github.change_requests == []
    assert github.file_list_requests == [(REPOSITORY, NUMBER)]
    check_prompt = llm_client.prompts[-1]
    assert "src/pricing.py" in check_prompt
    assert "src/generated/model.py" not in check_prompt


def test_a_noise_file_never_reaches_the_prompt(tmp_path, llm_client):
    github = make_github(
        code_change=make_code_change(
            diff=DIFF + LOCK_FILE_SECTION, changed_files=("src/pricing.py", "src/yarn.lock")
        )
    )

    run_event(github, llm_client, tmp_path)

    # Small and without ignored_paths: the whole diff in one request, filtered the same way.
    assert github.file_list_requests == []
    check_prompt = llm_client.prompts[-1]
    assert "return total * 0.9" in check_prompt
    assert "yarn.lock" not in check_prompt


def test_a_pull_request_of_only_noise_files_gets_a_comment_and_no_llm_call(tmp_path, llm_client):
    github = make_github(
        code_change=make_code_change(diff=LOCK_FILE_SECTION, changed_files=("src/yarn.lock",))
    )

    run_event(github, llm_client, tmp_path)

    body = github.published[0][2]
    assert "check not run" in body
    assert "nothing is checked" in body
    assert "src/yarn.lock (lock file)" in body
    assert llm_client.call_count == 0


IGNORED_CAP_SECTION = (
    "diff --git a/src/legacy/cap.py b/src/legacy/cap.py\n"
    "--- a/src/legacy/cap.py\n"
    "+++ b/src/legacy/cap.py\n"
    "@@ -1 +1 @@\n"
    "-MAX_DISCOUNT = 40\n"
    "+MAX_DISCOUNT = 50\n"
)


def make_github_with_an_ignored_file():
    return make_github(
        config_text=CONFIG_TEXT + "ignored_paths: ['src/legacy/**']\n",
        code_change=make_code_change(
            diff=DIFF + IGNORED_CAP_SECTION,
            changed_files=("src/pricing.py", "src/legacy/cap.py"),
        ),
    )


def test_a_requirement_not_found_with_an_ignored_file_is_not_verified(tmp_path, llm_client):
    # ADR-0015: the cap may sit in the ignored file, so MISSING would be a guess.
    github = make_github_with_an_ignored_file()

    run_event(github, llm_client, tmp_path)

    body = github.published[0][2]
    # REQ-001 rests on code the check read: it stays DONE.
    assert "| REQ-001 | DONE |" in body
    assert "Not verified: files PRDrift did not read" in body
    assert (
        "Why not verified: it may sit in files PRDrift did not read: src/legacy/cap.py "
        "(ignored path)"
    ) in body
    assert "- REQ-002: No cap in the changed code." in body
    assert "Not implemented in this diff" not in body


def test_a_cached_check_is_marked_not_verified_again(tmp_path, llm_client):
    github = make_github_with_an_ignored_file()
    run_event(github, llm_client, tmp_path)

    run_event(github, llm_client, tmp_path, run_id="run-2")

    assert llm_client.call_count == 2  # the extraction and the first check only
    body = github.published[-1][2]
    assert "Why not verified: it may sit in files PRDrift did not read" in body
    assert "- REQ-002: No cap in the changed code." in body


def test_a_dropped_lock_file_keeps_missing(tmp_path, llm_client):
    github = make_github(
        code_change=make_code_change(
            diff=DIFF + LOCK_FILE_SECTION, changed_files=("src/pricing.py", "src/yarn.lock")
        )
    )

    run_event(github, llm_client, tmp_path)

    body = github.published[0][2]
    assert "- REQ-002: No cap in the changed code." in body
    assert "Not verified" not in body


LOGO_SECTION = (
    "diff --git a/static/logo.png b/static/logo.png\n"
    "new file mode 100644\n"
    "index 0000000..3333333\n"
    "Binary files /dev/null and b/static/logo.png differ\n"
)


def test_an_added_image_keeps_a_forgotten_limit_missing(tmp_path, llm_client):
    # REQ-002 is a cap (category limit): an image cannot implement it, so it is not hidden.
    github = make_github(
        code_change=make_code_change(
            diff=DIFF + LOGO_SECTION, changed_files=("src/pricing.py", "static/logo.png")
        )
    )

    run_event(github, llm_client, tmp_path)

    body = github.published[0][2]
    assert "Not implemented in this diff" in body
    assert "- REQ-002: No cap in the changed code." in body
    assert "Not verified" not in body


def test_comment_command_on_a_pull_request_too_large_for_one_diff_is_checked(tmp_path, llm_client):
    github = make_github(change_error=DiffTooLargeError("octo-org/shop#7: too large"))

    run_event(github, llm_client, tmp_path, event=make_comment_event())

    # The refs come first (for the config), then the file list: no "skipped" comment.
    assert (REPOSITORY, CONFIG_PATH, BASE_SHA) in github.file_requests
    assert github.file_list_requests == [(REPOSITORY, NUMBER)]
    assert "| REQ-001 | DONE |" in github.published[0][2]


# --- a PR over the size cap: each requirement on its retrieved code (ADR-0025) ---

# The extraction, the rewrite and the check each read their own fields from this one answer.
RETRIEVAL_ANSWER = json.dumps(
    EXTRACTION_ANSWER | CHECK_ANSWER | {"english_text": "A price rule.", "keywords": ["price"]}
)
HEAD_PRICING_TEXT = "def price(total):\n    return total * 0.9\n"
OVER_CAP_DIFF = DIFF + "+" * (MAX_DIFF_CHARACTERS - len(DIFF) + 1)


def make_over_cap_github(diff=OVER_CAP_DIFF, changed_files=("src/pricing.py",), **fields):
    github = make_github(
        code_change=make_code_change(diff=diff, changed_files=changed_files), **fields
    )
    github.files[("src/pricing.py", HEAD_SHA)] = HEAD_PRICING_TEXT
    return github


# Made up: what a provider may put into its error text and nobody may read in a PR comment.
PLANTED_ACCOUNT_ID = "org_01madeupmadeup"
PLANTED_KEY = "sk-" + "madeup" * 4
PROVIDER_ERROR_TEXT = (
    f"Rate limit reached in organization `{PLANTED_ACCOUNT_ID}` for key {PLANTED_KEY}"
)


def assert_no_provider_text(body):
    """Fail when a PR comment holds a planted value, also with Markdown escapes inside it."""
    readable_body = body.replace("\\", "")
    assert PLANTED_ACCOUNT_ID not in readable_body
    assert PLANTED_KEY not in readable_body
    assert "Rate limit reached" not in readable_body


class FailingPassageEmbedder(FakeEmbedder):
    """Fails every call, as Cloudflare does when its daily allowance is used up."""

    def embed(self, texts):
        raise EmbeddingServiceError(
            f"code 4006: {PROVIDER_ERROR_TEXT}", public_reason="the daily allowance is used up"
        )


class FailingOnCallLLMClient(FakeLLMClient):
    """Answers like FakeLLMClient, but raises a provider error on one call number."""

    def __init__(self, answer_text, failing_call, message="provider down", status_code=503):
        super().__init__(answer_text)
        self.failing_call = failing_call
        self.provider_error = LLMProviderError(message, status_code)

    def ask_for_json(self, prompt, json_schema):
        if self.call_count + 1 == self.failing_call:
            self.call_count += 1
            raise self.provider_error
        return super().ask_for_json(prompt, json_schema)


def make_failing_search_embedders():
    return SearchEmbedders(query_embedder=FakeEmbedder(), passage_embedder=FailingPassageEmbedder())


def test_diff_over_the_limit_is_checked_on_retrieved_code_one_call_per_requirement(tmp_path):
    llm_client = FakeLLMClient(RETRIEVAL_ANSWER)
    github = make_over_cap_github()

    run_event(github, llm_client, tmp_path)

    # The head file is read, never the whole diff sent: one extraction, two rewrites, two checks.
    assert (REPOSITORY, "src/pricing.py", HEAD_SHA) in github.file_requests
    check_prompts = [prompt for prompt in llm_client.prompts if "<diff>" in prompt]
    assert len(check_prompts) == 2
    assert all(len(prompt) < MAX_DIFF_CHARACTERS for prompt in check_prompts)
    body = github.published[0][2]
    # The diff is joined again after the noise filter, which ends its last line: one more character.
    assert "This diff has 200002 characters, more than the 200000 one check reads" in body
    assert (
        "on the 20 parts of the changed files nearest to it, found by `fake-embedding-model`"
        in body
    )
    assert "| REQ-001 | DONE |" in body
    assert "- REQ-002: No cap in the changed code." in body
    assert "Not judged for this pull request" in body
    # The search embedders close before the comment is rendered, so their cost is in the footer.
    assert "embeddings `local/fake-embedding-model` cost $0.0000" in body
    assert "2 check calls, 0 answers from the cache</sub>" in body


def test_a_file_unreadable_at_the_head_makes_a_missing_over_the_limit_not_verified(tmp_path):
    # ADR-0015: over the size cap the files are read at the head commit, and one may be too large
    # there; the cap may sit in it, so MISSING would be a guess and the comment names the file.
    diff = make_added_file_section("src/limits.py", "CAP = 50") + OVER_CAP_DIFF
    github = make_over_cap_github(
        diff=diff,
        changed_files=("src/limits.py", "src/pricing.py"),
        file_errors={
            ("src/limits.py", HEAD_SHA): UnusableFileError(
                "src/limits.py: 1200000 bytes, more than the limit of 1000000"
            )
        },
    )

    run_event(github, FakeLLMClient(RETRIEVAL_ANSWER), tmp_path)

    body = github.published[0][2]
    assert "| REQ-001 | DONE |" in body
    assert (
        "Why not verified: it may sit in files PRDrift did not read: src/limits.py "
        "(unreadable at head)"
    ) in body


@pytest.mark.parametrize(
    ("path", "path_in_diff"),
    [("a:notes.py", "a:notes.py"), ("src/a\\b.py", r"src/a\\b.py")],
)
def test_a_file_with_a_path_we_do_not_read_is_unread_over_the_limit(
    tmp_path, monkeypatch, path, path_in_diff
):
    # git on Linux allows both names. The path check of the real client answers for the odd file.
    def answer(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request may be sent for this path")

    github = make_over_cap_github(
        diff=make_added_file_section(path_in_diff, "CAP = 50", is_quoted=path != path_in_diff)
        + OVER_CAP_DIFF,
        changed_files=(path, "src/pricing.py"),
    )
    read_from_fake = github.get_file_text
    real_client = GitHubClient("token-not-real", transport=httpx.MockTransport(answer))

    def read_file_text(repository, file_path, ref):
        if file_path == path:
            return real_client.get_file_text(repository, file_path, ref)
        return read_from_fake(repository, file_path, ref)

    monkeypatch.setattr(github, "get_file_text", read_file_text)

    outcome = run_event(github, FakeLLMClient(RETRIEVAL_ANSWER), tmp_path)

    assert outcome == "published"
    body = github.published[0][2]
    assert "| REQ-001 | DONE |" in body
    [unread_line] = [line for line in body.splitlines() if "Why not verified:" in line]
    assert path in unread_line.replace("\\\\", "\\")
    assert "(unreadable at head)" in unread_line


def test_the_cost_of_a_run_over_the_limit_is_the_sum_of_all_its_calls(tmp_path):
    paid_client = make_paid_client(answer_text=RETRIEVAL_ANSWER)

    run_history = run_with_history(make_over_cap_github(), paid_client, tmp_path)

    # One extraction, two search query rewrites and two checks, each the same price.
    [(_, run)] = run_history.runs
    assert paid_client.call_count == 5
    assert run.cost_usd == pytest.approx(5 * compute_one_paid_call_cost())


def test_a_paid_code_search_is_published_with_its_embedding_cost_in_the_ledger(tmp_path):
    tokens_per_request = 100_000
    request_count = 0

    def answer_like_voyage(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        vector = [1.0] + [0.0] * (VOYAGE_VECTOR_SIZE - 1)
        text_count = len(json.loads(request.content)["input"])
        rows = [{"index": index, "embedding": vector} for index in range(text_count)]
        return httpx.Response(
            200, json={"data": rows, "usage": {"total_tokens": tokens_per_request}}
        )

    voyage_embedders = [
        VoyageEmbedder(
            SecretStr("key-not-real"),
            text_role=text_role,
            client=httpx.Client(transport=httpx.MockTransport(answer_like_voyage)),
            pacer=RequestPacer(0),
        )
        for text_role in ("query", "passage")
    ]
    storage = replace(
        make_file_storage(tmp_path),
        code_search=make_code_search_tools(lambda: SearchEmbedders(*voyage_embedders)),
    )
    github = make_over_cap_github()

    outcome = run_event(github, FakeLLMClient(RETRIEVAL_ANSWER), tmp_path, storage=storage)

    assert outcome == "published"
    entries = choose_entries_of_kind(read_ledger(tmp_path / LEDGER_FILE_NAME), "embedding")
    assert [entry.model for entry in entries] == ["voyage:voyage-4"] * 2
    # $0.06 per million tokens.
    expected_cost = request_count * tokens_per_request * 0.06 / 1_000_000
    assert sum(entry.cost_usd or 0.0 for entry in entries) == pytest.approx(expected_cost)
    [(_, _, body)] = github.published
    assert f"embeddings `voyage/voyage:voyage-4` cost ${expected_cost:.4f}" in body
    assert all(embedder.client.is_closed for embedder in voyage_embedders)


def test_a_connection_that_fails_to_close_does_not_stop_the_comment(tmp_path, caplog):
    query_embedder = ClosingFakeEmbedder(close_error=RuntimeError("connection lost"))
    passage_embedder = ClosingFakeEmbedder()
    storage = replace(
        make_file_storage(tmp_path),
        code_search=make_code_search_tools(
            lambda: SearchEmbedders(query_embedder, passage_embedder)
        ),
    )
    github = make_over_cap_github()

    outcome = run_event(github, FakeLLMClient(RETRIEVAL_ANSWER), tmp_path, storage=storage)

    assert outcome == "published"
    assert len(github.published) == 1
    assert passage_embedder.is_closed
    assert "could not close the search embedders" in caplog.text


def test_a_second_run_over_the_limit_takes_every_answer_from_the_cache(tmp_path):
    storage = make_file_storage(tmp_path)
    github = make_over_cap_github()
    run_event(github, FakeLLMClient(RETRIEVAL_ANSWER), tmp_path, storage=storage)
    second_client = FakeLLMClient(RETRIEVAL_ANSWER)

    run_event(github, second_client, tmp_path, storage=storage)

    assert second_client.call_count == 0
    assert "0 check calls, 2 answers from the cache</sub>" in github.published[1][2]
    # The counts sit after the cost, so the same result keeps its fingerprint: updated in place.
    assert github.created_comment_count == 1


def test_a_failed_code_search_fails_the_run_and_says_so_in_one_line(tmp_path, caplog):
    llm_client = FakeLLMClient(RETRIEVAL_ANSWER)
    github = make_over_cap_github()
    storage = replace(
        make_file_storage(tmp_path),
        code_search=make_code_search_tools(make_embedders=make_failing_search_embedders),
        run_history=RecordingRunHistory(),
    )

    outcome = run_event(github, llm_client, tmp_path, storage=storage)

    assert outcome == "failed"
    body = github.published[0][2]
    assert "check not run" in body
    assert "the code search for it failed" in body
    assert "the daily allowance is used up" in body
    assert_no_provider_text(body)
    # The full text is for the owner of the server.
    assert PROVIDER_ERROR_TEXT in caplog.text
    assert "/drift check" in body
    assert [prompt for prompt in llm_client.prompts if "<diff>" in prompt] == []
    [(_, run)] = storage.run_history.runs
    assert (run.outcome, run.error_type) == ("failed", "CodeSearchError")


def test_a_refused_search_query_names_the_kind_of_refusal_not_the_providers_text(tmp_path, caplog):
    # Call 1 is the extraction, call 2 the search query of the first requirement.
    llm_client = FailingOnCallLLMClient(
        RETRIEVAL_ANSWER, failing_call=2, message=PROVIDER_ERROR_TEXT, status_code=429
    )
    github = make_over_cap_github()

    outcome = run_event(github, llm_client, tmp_path)

    assert outcome == "failed"
    body = github.published[0][2]
    assert "a rate limit or a quota of the LLM provider is reached (HTTP 429)" in body
    assert_no_provider_text(body)
    assert PROVIDER_ERROR_TEXT in caplog.text


def test_a_failed_check_call_over_the_limit_publishes_nothing(tmp_path):
    # Calls 1-3 are the extraction and the two rewrites; the first check call fails.
    llm_client = FailingOnCallLLMClient(RETRIEVAL_ANSWER, failing_call=4)
    github = make_over_cap_github()

    outcome = run_event(github, llm_client, tmp_path)

    assert outcome == "failed"
    assert github.published == []


def test_a_run_over_the_limit_records_the_selection_the_prompt_and_the_secret_counts(tmp_path):
    _, storage = make_registered_storage(tmp_path)
    run_history = RecordingRunHistory()
    storage = replace(storage, run_history=run_history)
    aws_key_id = "AKIA" + "Z7QX" + "PLMN" * 3
    github = make_over_cap_github(config_text=REGISTERED_CONFIG_TEXT)
    github.files[("src/pricing.py", HEAD_SHA)] = (
        f'def price(total):\n    key = "{aws_key_id}"\n    return total * 0.9\n'
    )
    llm_client = FakeLLMClient(RETRIEVAL_ANSWER)

    run_event(github, llm_client, tmp_path, storage=storage)

    [(_, run)] = run_history.runs
    assert run.outcome == "published"
    assert run.check_prompt_version == "v5"
    assert sum(run.masked_secret_counts.values()) == 1
    [document_check] = run.document_checks
    assert document_check.code_selection is not None
    assert set(document_check.code_selection) == {"REQ-001", "REQ-002"}
    [chunk_record] = document_check.code_selection["REQ-001"]
    assert chunk_record.path == "src/pricing.py"
    assert aws_key_id not in repr(run)
    assert all(aws_key_id not in prompt for prompt in llm_client.prompts)


def test_diff_of_exactly_the_limit_is_checked(tmp_path, llm_client):
    # The last line ends with a line break, as every diff section the check reads does.
    long_diff = DIFF + "+" * (MAX_DIFF_CHARACTERS - len(DIFF) - 1) + "\n"
    github = make_github(code_change=make_code_change(diff=long_diff))

    run_event(github, llm_client, tmp_path)

    assert "| REQ-001 | DONE |" in github.published[0][2]


def test_long_diff_that_no_prd_covers_publishes_nothing(tmp_path, llm_client):
    long_diff = "+" * (MAX_DIFF_CHARACTERS + 1)
    github = make_github(code_change=make_code_change(diff=long_diff, changed_files=("README.md",)))

    run_event(github, llm_client, tmp_path)

    assert github.published == []


def test_new_check_on_reused_requirements_reports_its_own_cost(tmp_path):
    llm_client = FakeLLMClient(
        FULL_ANSWER,
        provider="anthropic",
        model="claude-opus-5-5",
        input_tokens=1000,
        output_tokens=100,
    )
    run_event(make_github(), llm_client, tmp_path, run_id="first-run")
    second_github = make_github(code_change=make_code_change(diff=DIFF + "+# one more line\n"))

    run_event(second_github, llm_client, tmp_path, run_id="second-run")

    expected_cost = compute_cost_usd("anthropic", "claude-opus-5-5", 1000, 100)
    assert f"cost ${expected_cost:.4f}" in second_github.published[0][2]


def test_prd_without_requirements_pays_for_no_check(tmp_path):
    llm_client = FakeLLMClient(json.dumps({"requirements": [], **CHECK_ANSWER}))
    github = make_github()

    run_event(github, llm_client, tmp_path)

    # The extraction only.
    assert llm_client.call_count == 1
    assert "No requirements were checked." in github.published[0][2]
    assert list((tmp_path / "check_cache").glob("*.json")) == []


def test_prd_without_requirements_costs_nothing_the_second_time(tmp_path):
    llm_client = FakeLLMClient(json.dumps({"requirements": [], **CHECK_ANSWER}))
    github = make_github()
    run_event(github, llm_client, tmp_path)

    run_event(github, llm_client, tmp_path)

    assert llm_client.call_count == 1
    assert "cost $0.0000" in github.published[1][2]


@pytest.mark.parametrize("empty_text", ["", "  \n\t\n"], ids=["no bytes", "only whitespace"])
def test_empty_prd_file_gives_a_comment_and_no_llm_call(tmp_path, llm_client, empty_text):
    github = make_github()
    github.files[(PRD_PATH, BASE_SHA)] = empty_text

    run_event(github, llm_client, tmp_path)

    assert "docs/pricing.md: the file is empty" in github.published[0][2]
    assert llm_client.call_count == 0


def test_comment_names_the_commit_it_checked(tmp_path, llm_client):
    github = make_github()

    run_event(github, llm_client, tmp_path)

    assert f"commit `{HEAD_SHA[:7]}`" in github.published[0][2]


def test_cache_file_lives_under_check_cache(tmp_path, llm_client):
    run_event(make_github(), llm_client, tmp_path)

    expected_path = get_check_cache_path("x", tmp_path).parent
    assert len(list(expected_path.glob("*.json"))) == 1


# Documents registered by name (ADR-0017): .prdrift.yml names them with "document:".
REGISTERED_CONFIG_TEXT = "documents:\n  - document: pricing\n    paths: ['src/**']\n"


REPOSITORY_KEY = RepositoryKey(host="github", external_id=REPOSITORY_ID, full_name=REPOSITORY)
GIFT_CARDS = make_requirement(
    "REQ-003", text="Gift cards get no discount.", quote="Gift cards get no discount."
)
PRD_TEXT_WITH_GIFT_CARDS = PRD_TEXT + "\nGift cards get no discount.\n"
# The model gave a sentence that no PRD of these tests has.
INVENTED = make_requirement(
    "REQ-003", text="Refunds take 3 days.", quote="Refunds are paid within 3 days."
)
FIRST_REQUIREMENTS = [
    make_requirement(
        "REQ-001",
        text="Orders of 100 get 10% off.",
        quote=EXTRACTION_ANSWER["requirements"][0]["quote"],
    ),
    make_requirement(
        "REQ-002",
        text="The discount is capped.",
        quote="The discount is capped at 50.",
        category="limit",
    ),
]


def accept(requirement):
    return RequirementDecision(requirement=requirement, decision="accepted")


class DecisionStore(LocalFileStore):
    """The file store plus document versions and decisions, kept the way the Postgres store does.

    Documents in review_states are found by DocumentKey; the save of another document adds its
    list as version 1 with no decision. It records the document of every save and every decision.
    """

    keeps_approvals = True

    def __init__(
        self,
        data_dir: Path,
        review_states: Mapping[DocumentKey, DocumentReviewState] | None = None,
    ) -> None:
        super().__init__(data_dir)
        self.review_states = dict(review_states or {})
        self.saved_documents: list[DocumentKey] = []
        self.saved_decisions: list[tuple[DocumentKey, str, Decision, str, DecisionSource]] = []

    def load_document_review(
        self, tenant_id: str, document: DocumentKey
    ) -> DocumentReviewState | None:
        self.refuse_other_tenant(tenant_id)
        return self.review_states.get(document)

    def save_ingest_result(
        self,
        tenant_id: str,
        document: DocumentKey,
        snapshot: Snapshot,
        requirement_set: RequirementSet,
    ) -> list[Requirement]:
        self.saved_documents.append(document)
        requirements = super().save_ingest_result(tenant_id, document, snapshot, requirement_set)
        if document not in self.review_states:
            newest = StoredRequirementSet(
                set_id=100, version_number=1, snapshot=snapshot, requirements=requirements
            )
            self.review_states[document] = DocumentReviewState(newest=newest, decisions=[])
        return requirements

    def save_requirement_decisions(
        self,
        tenant_id: str,
        set_id: int,
        decisions: list[RequirementDecision],
        decided_by: str,
        source: DecisionSource,
    ) -> None:
        self.refuse_other_tenant(tenant_id)
        for document, review_state in self.review_states.items():
            if review_state.newest.set_id == set_id:
                self.saved_decisions.extend(
                    (document, decision.requirement.req_id, decision.decision, decided_by, source)
                    for decision in decisions
                )
                review_state.decisions.extend(decisions)
                return
        raise LookupError(f"no set {set_id}")


class FileStoreWithRegisteredDocuments(DecisionStore):
    """A store that knows registered documents but keeps no decisions, like the file store."""

    keeps_approvals = False


def make_stored_set(set_id, version_number, requirements, tmp_path, prd_text=PRD_TEXT):
    prd_copy = tmp_path / f"pricing_v{version_number}.md"
    prd_copy.write_text(prd_text, encoding="utf-8")
    return StoredRequirementSet(
        set_id=set_id,
        version_number=version_number,
        snapshot=SNAPSHOT_READERS[".md"](prd_copy),
        requirements=requirements,
    )


def make_registered_storage(
    tmp_path,
    accepted=FIRST_REQUIREMENTS,
    newest_requirements=None,
    store_class=DecisionStore,
    newest_prd_text=PRD_TEXT,
):
    """Return a store with the registered document "pricing" and a WebhookStorage around it.

    accepted are accepted already; newest_requirements makes version 2 the newest one, read from
    newest_prd_text.
    """
    newest = make_stored_set(1, 1, FIRST_REQUIREMENTS, tmp_path)
    if newest_requirements is not None:
        newest = make_stored_set(2, 2, newest_requirements, tmp_path, newest_prd_text)
    review_state = DocumentReviewState(
        newest=newest, decisions=[accept(requirement) for requirement in accepted]
    )
    data_dir = tmp_path / "data"
    store = store_class(data_dir, {DocumentKey(name="pricing"): review_state})
    return store, replace(make_file_storage(data_dir), snapshot_store=store)


def test_registered_document_is_checked_without_reading_a_prd(tmp_path, llm_client):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    store, storage = make_registered_storage(tmp_path)

    run_event(github, llm_client, tmp_path, storage=storage)

    body = github.published[0][2]
    assert "#### PRD: pricing" in body
    # Only the check: the requirements were stored when the document was registered.
    assert llm_client.call_count == 1
    assert [path for _, path, _ in github.file_requests] == [CONFIG_PATH]
    assert store.saved_documents == []


def test_unknown_registered_name_gives_a_comment_and_no_llm_call(tmp_path, llm_client):
    config_text = "documents:\n  - document: checkout\n    paths: ['src/**']\n"
    github = make_github(config_text=config_text)
    _, storage = make_registered_storage(tmp_path)

    run_event(github, llm_client, tmp_path, storage=storage)

    body = github.published[0][2]
    assert "check not run" in body
    assert "document 'checkout': no document is registered under this name" in body
    assert "--name checkout" in body
    # Markdown escapes "_", and GitHub shows "PRDRIFT_STORAGE".
    assert "registered documents need PRDRIFT\\_STORAGE=postgres" in body
    assert llm_client.call_count == 0


def test_unknown_name_after_a_prd_entry_still_makes_no_llm_call(tmp_path, llm_client):
    # The names are looked up before any entry is checked, so the prd: entry is not paid for.
    config_text = (
        f"documents:\n  - prd: {PRD_PATH}\n    paths: ['src/**']\n"
        "  - document: checkout\n    paths: ['src/**']\n"
    )
    github = make_github(config_text=config_text)
    _, storage = make_registered_storage(tmp_path)

    run_event(github, llm_client, tmp_path, storage=storage)

    assert "check not run" in github.published[0][2]
    assert llm_client.call_count == 0


def test_prd_entry_is_stored_under_its_path_in_the_repository(tmp_path, llm_client):
    github = make_github()
    store, storage = make_registered_storage(tmp_path)

    run_event(github, llm_client, tmp_path, storage=storage)

    repository = RepositoryKey(host="github", external_id=REPOSITORY_ID, full_name=REPOSITORY)
    assert store.saved_documents == [DocumentKey(name=PRD_PATH, repository=repository)]


def test_registered_document_says_how_many_accepted_requirements_were_checked(tmp_path, llm_client):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    _, storage = make_registered_storage(tmp_path)

    run_event(github, llm_client, tmp_path, storage=storage)

    body = github.published[0][2]
    assert "Checked 2 requirements of version 1, accepted by the PM." in body
    assert "Waiting for the PM" not in body


def test_document_with_nothing_accepted_is_not_checked(tmp_path, llm_client):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    _, storage = make_registered_storage(tmp_path, accepted=[])

    run_event(github, llm_client, tmp_path, storage=storage)

    body = github.published[0][2]
    assert "Not checked: no requirement of this document is accepted yet." in body
    assert "Version 1: 2 requirements waiting for a decision" in body
    assert "- New REQ-001: Orders of 100 get 10% off." in body
    assert "**/drift approve pricing**" in body
    assert "| REQ-ID |" not in body
    assert llm_client.call_count == 0


def test_accepted_requirements_are_checked_while_new_ones_wait(tmp_path, llm_client):
    # Owner decision: one waiting requirement does not hold the accepted ones back.
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    _, storage = make_registered_storage(
        tmp_path,
        newest_requirements=[*FIRST_REQUIREMENTS, GIFT_CARDS],
        newest_prd_text=PRD_TEXT_WITH_GIFT_CARDS,
    )

    run_event(github, llm_client, tmp_path, storage=storage)

    body = github.published[0][2]
    assert "Checked 2 requirements of version 2, accepted by the PM." in body
    assert "Version 2: 1 requirement waiting for a decision" in body
    assert "- New REQ-003: Gift cards get no discount." in body
    [check_prompt] = llm_client.prompts
    assert "The discount is capped." in check_prompt
    assert "Gift cards get no discount." not in check_prompt


def test_file_storage_checks_and_says_nobody_approved(tmp_path, llm_client):
    github = make_github()

    run_event(github, llm_client, tmp_path)

    body = github.published[0][2]
    assert "Checked against a requirement list that nobody approved" in body
    assert "PRDRIFT\\_STORAGE=files" in body
    assert "| REQ-001 | DONE |" in body


def test_registered_document_without_decisions_kept_is_checked_with_the_note(tmp_path, llm_client):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    _, storage = make_registered_storage(
        tmp_path, accepted=[], store_class=FileStoreWithRegisteredDocuments
    )

    run_event(github, llm_client, tmp_path, storage=storage)

    body = github.published[0][2]
    assert "Checked against a requirement list that nobody approved" in body
    assert llm_client.call_count == 1


def test_first_prd_file_is_extracted_but_not_checked(tmp_path, llm_client):
    # The extraction must run: without a stored list nobody could decide on anything.
    github = make_github()
    store = DecisionStore(tmp_path / "data")
    storage = replace(make_file_storage(tmp_path / "data"), snapshot_store=store)

    run_event(github, llm_client, tmp_path, storage=storage)

    body = github.published[0][2]
    assert "Not checked: no requirement of this document is accepted yet." in body
    assert "**/drift approve docs/pricing.md**" in body
    assert llm_client.call_count == 1


def test_approve_without_ids_accepts_every_waiting_requirement_and_checks(tmp_path, llm_client):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    store, storage = make_registered_storage(tmp_path, accepted=[])
    event = make_comment_event(body="/drift approve pricing")

    run_event(github, llm_client, tmp_path, event=event, storage=storage)

    pricing = DocumentKey(name="pricing")
    assert store.saved_decisions == [
        (pricing, "REQ-001", "accepted", "pm-alice", "pr_command"),
        (pricing, "REQ-002", "accepted", "pm-alice", "pr_command"),
    ]
    body = github.published[0][2]
    assert "Accepted REQ-001, REQ-002 of pricing version 1: they are checked from now on." in body
    assert "| REQ-001 | DONE |" in body


def test_approve_with_ids_accepts_only_those(tmp_path, llm_client):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    store, storage = make_registered_storage(tmp_path, accepted=[])
    event = make_comment_event(body="/drift approve pricing req-002")

    run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert [decision[1:3] for decision in store.saved_decisions] == [("REQ-002", "accepted")]
    body = github.published[0][2]
    assert "Checked 1 requirement of version 1" in body
    assert "- New REQ-001:" in body


def test_reject_marks_a_requirement_that_is_never_checked(tmp_path, llm_client):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    store, storage = make_registered_storage(tmp_path, accepted=FIRST_REQUIREMENTS[:1])
    event = make_comment_event(body="/drift reject pricing REQ-002")

    run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert [decision[1:3] for decision in store.saved_decisions] == [
        ("REQ-002", "not_a_requirement")
    ]
    body = github.published[0][2]
    assert "Marked REQ-002 of pricing version 1 as not a requirement" in body
    assert "Waiting for the PM" not in body


def test_reject_without_ids_says_which_ids_to_name(tmp_path, llm_client):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    store, storage = make_registered_storage(tmp_path, accepted=[])
    event = make_comment_event(body="/drift reject pricing")

    run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert store.saved_decisions == []
    body = github.published[0][2]
    assert "Nothing decided: pricing: name the requirements" in body
    assert "/drift reject pricing REQ-003" in body


def test_an_unknown_id_decides_nothing_and_keeps_the_check(tmp_path, llm_client):
    # Review of DRIFT-15: a typo in a command must not wipe the check the PR already shows.
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    store, storage = make_registered_storage(tmp_path)
    run_event(github, llm_client, tmp_path, storage=storage)
    event = make_comment_event(body="/drift approve pricing REQ-001 REQ-099")

    run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert store.saved_decisions == []
    body = github.published[-1][2]
    assert "Nothing decided: pricing: the newest version has no REQ-099" in body
    assert "| REQ-001 | DONE |" in body
    assert "check not run" not in body


def test_a_decision_on_an_accepted_requirement_is_not_stored_again(tmp_path, llm_client):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    store, storage = make_registered_storage(tmp_path, accepted=FIRST_REQUIREMENTS[:1])
    event = make_comment_event(body="/drift approve pricing REQ-001 REQ-002")

    run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert [decision[1] for decision in store.saved_decisions] == ["REQ-002"]
    body = github.published[0][2]
    assert "Accepted REQ-002 of pricing version 1" in body
    assert "REQ-001 accepted already." in body


def test_a_rejected_requirement_can_be_accepted_later(tmp_path, llm_client):
    # A changed mind: the reject is not "already", the new decision is stored.
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    store, storage = make_registered_storage(tmp_path, accepted=[])
    run_event(
        github,
        llm_client,
        tmp_path,
        storage=storage,
        event=make_comment_event(body="/drift reject pricing REQ-002"),
    )

    run_event(
        github,
        llm_client,
        tmp_path,
        storage=storage,
        event=make_comment_event(body="/drift approve pricing REQ-002"),
    )

    assert [decision[1:3] for decision in store.saved_decisions] == [
        ("REQ-002", "not_a_requirement"),
        ("REQ-002", "accepted"),
    ]


def test_approve_for_a_prd_file_decides_on_the_document_of_this_repository(tmp_path, llm_client):
    github = make_github()
    store = DecisionStore(tmp_path / "data")
    storage = replace(make_file_storage(tmp_path / "data"), snapshot_store=store)
    # The first run stores the list, the comment then accepts it.
    run_event(github, llm_client, tmp_path, storage=storage)
    event = make_comment_event(body=f"/drift approve {PRD_PATH}")

    run_event(github, llm_client, tmp_path, event=event, storage=storage)

    document = DocumentKey(name=PRD_PATH, repository=REPOSITORY_KEY)
    assert {decision[0] for decision in store.saved_decisions} == {document}
    assert "| REQ-001 | DONE |" in github.published[-1][2]


def test_a_decision_command_from_a_stranger_does_nothing(tmp_path, llm_client):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    store, storage = make_registered_storage(tmp_path, accepted=[])
    event = make_comment_event(author_association="NONE", body="/drift approve pricing")

    run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert store.saved_decisions == []
    assert github.published == []
    assert_nothing_was_read(github)
    assert llm_client.call_count == 0


@pytest.mark.parametrize(
    ("command", "decision"),
    [
        ("/drift approve pricing REQ-002", "accepted"),
        ("/drift reject pricing REQ-002", "not_a_requirement"),
    ],
)
def test_a_decision_command_reads_the_config_at_the_head_of_a_moved_base_branch(
    tmp_path, llm_client, command, decision
):
    # The config names "pricing" only since the base branch moved: at BASE_SHA the command
    # would decide nothing.
    moved_base_sha = "d" * 40
    github = make_github(base_branch_head_sha=moved_base_sha)
    github.files[(CONFIG_PATH, moved_base_sha)] = REGISTERED_CONFIG_TEXT
    store, storage = make_registered_storage(tmp_path, accepted=FIRST_REQUIREMENTS[:1])

    run_event(github, llm_client, tmp_path, event=make_comment_event(body=command), storage=storage)

    assert [saved[1:3] for saved in store.saved_decisions] == [("REQ-002", decision)]
    assert github.branch_requests == [(REPOSITORY, "main")]
    assert github.file_requests == [(REPOSITORY, CONFIG_PATH, moved_base_sha)]


def test_a_decision_for_a_name_not_in_the_config_is_said_above_the_check(tmp_path, llm_client):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    store, storage = make_registered_storage(tmp_path)
    event = make_comment_event(body="/drift approve checkout")

    run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert store.saved_decisions == []
    body = github.published[0][2]
    assert "Nothing decided: checkout: no documents entry of .prdrift.yml names it" in body
    assert "| REQ-001 | DONE |" in body


@pytest.mark.parametrize(
    ("config_text", "name", "expected"),
    [
        (REGISTERED_CONFIG_TEXT, "pricing", "pricing: no document is registered under this name"),
        (CONFIG_TEXT, PRD_PATH, f"{PRD_PATH}: no requirement list is stored yet"),
    ],
    ids=["registered", "prd file"],
)
def test_a_decision_before_any_stored_list_says_what_to_do(
    tmp_path, llm_client, config_text, name, expected
):
    github = make_github(config_text=config_text)
    store = DecisionStore(tmp_path / "data")
    storage = replace(make_file_storage(tmp_path / "data"), snapshot_store=store)
    event = make_comment_event(body=f"/drift approve {name}")

    run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert f"Nothing decided: {expected}" in github.published[0][2]
    assert store.saved_decisions == []


def test_a_decision_with_file_storage_says_postgres_is_needed(tmp_path, llm_client):
    github = make_github()
    event = make_comment_event(body=f"/drift approve {PRD_PATH}")

    run_event(github, llm_client, tmp_path, event=event)

    body = github.published[0][2]
    assert "Nothing decided: approval needs PRDRIFT\\_STORAGE=postgres" in body
    # The check of the file storage still runs, marked as unapproved.
    assert "Checked against a requirement list that nobody approved" in body


def test_approve_when_nothing_waits_changes_nothing(tmp_path, llm_client):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    store, storage = make_registered_storage(tmp_path)
    event = make_comment_event(body="/drift approve pricing")

    run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert store.saved_decisions == []
    assert "Nothing waits in version 1 of pricing: nothing changed." in github.published[0][2]


def test_a_decision_on_a_pr_with_no_linked_prd_still_answers(tmp_path, llm_client):
    github = make_github(
        config_text=REGISTERED_CONFIG_TEXT,
        code_change=make_code_change(changed_files=("README.md",)),
    )
    store, storage = make_registered_storage(tmp_path, accepted=[])
    event = make_comment_event(body="/drift approve pricing")

    run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert len(store.saved_decisions) == 2
    body = github.published[0][2]
    assert "### PRDrift: answer to a decision command" in body
    assert "match no paths of a PRD" in body
    assert "Accepted REQ-001, REQ-002 of pricing" in body
    assert llm_client.call_count == 0


def test_a_problem_after_a_decision_still_says_that_it_counts(tmp_path, llm_client):
    # Review of DRIFT-15: the decision is stored before the diff is read. A PR that changes only a
    # lock file has nothing to check, a problem found after the decision.
    lock_diff = (
        "diff --git a/src/package-lock.json b/src/package-lock.json\n"
        "--- a/src/package-lock.json\n"
        "+++ b/src/package-lock.json\n"
        "@@ -1 +1 @@\n"
        "-{}\n"
        "+{ }\n"
    )
    github = make_github(
        config_text=REGISTERED_CONFIG_TEXT,
        code_change=make_code_change(diff=lock_diff, changed_files=("src/package-lock.json",)),
    )
    store, storage = make_registered_storage(tmp_path, accepted=[])
    event = make_comment_event(body="/drift approve pricing")

    run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert len(store.saved_decisions) == 2
    body = github.published[0][2]
    assert "check not run" in body
    assert "Accepted REQ-001, REQ-002 of pricing" in body


def test_accepted_requirements_stay_checked_when_the_model_rewords_or_drops_them(
    tmp_path, llm_client
):
    # PM review of DRIFT-15: the PM changed one sentence, the model reworded REQ-001 and dropped
    # REQ-002. Both stay checked as accepted; only the new sentence waits.
    reworded = FIRST_REQUIREMENTS[0].model_copy(update={"text": "Every order of 100 gets 10% off."})
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    _, storage = make_registered_storage(
        tmp_path,
        newest_requirements=[reworded, GIFT_CARDS],
        newest_prd_text=PRD_TEXT_WITH_GIFT_CARDS,
    )

    run_event(github, llm_client, tmp_path, storage=storage)

    body = github.published[0][2]
    assert "Checked 2 requirements of version 2, accepted by the PM." in body
    assert "Version 2: 1 requirement waiting for a decision" in body
    assert "- New reading of REQ-001 (text: Every order of 100 gets 10% off.): the" in body
    assert "- Lost REQ-002: The discount is capped. (still checked as accepted" in body
    [check_prompt] = llm_client.prompts
    assert "Orders of 100 get 10% off." in check_prompt
    assert "The discount is capped." in check_prompt
    assert "Every order of 100 gets 10% off." not in check_prompt


def test_a_lost_requirement_can_be_rejected_by_its_id(tmp_path, llm_client):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    store, storage = make_registered_storage(tmp_path, newest_requirements=FIRST_REQUIREMENTS[:1])
    event = make_comment_event(body="/drift reject pricing REQ-002 dropped from the product")

    run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert [decision[1:3] for decision in store.saved_decisions] == [
        ("REQ-002", "not_a_requirement")
    ]
    body = github.published[0][2]
    assert "Marked REQ-002 of pricing version 2 as not a requirement (dropped from the" in body
    assert "it is never checked" in body
    assert "Lost REQ-002" not in body


def test_accepting_a_lost_requirement_says_it_is_accepted_already(tmp_path, llm_client):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    store, storage = make_registered_storage(tmp_path, newest_requirements=FIRST_REQUIREMENTS[:1])
    event = make_comment_event(body="/drift approve pricing REQ-002")

    run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert store.saved_decisions == []
    assert "REQ-002 accepted already." in github.published[0][2]


class SlowFakeLLMClient(FakeLLMClient):
    """A FakeLLMClient that takes a while to answer, so two parallel runs overlap in the call."""

    def __init__(self, answer_text: str, delay_seconds: float) -> None:
        super().__init__(answer_text)
        self.delay_seconds = delay_seconds
        self.count_guard = threading.Lock()

    def ask_for_json(self, prompt: str, json_schema: dict[str, Any]) -> LLMAnswer:
        with self.count_guard:
            answer = super().ask_for_json(prompt, json_schema)
        time.sleep(self.delay_seconds)
        return answer


def test_two_parallel_deliveries_of_one_head_pay_once_and_make_one_comment(tmp_path):
    # A push and "/drift check" a few seconds apart: two deliveries, two worker threads.
    github = make_github()
    llm_client = SlowFakeLLMClient(FULL_ANSWER, delay_seconds=0.2)
    storage = make_file_storage(tmp_path)
    events = [make_pull_request_event(), make_comment_event()]
    threads = [
        threading.Thread(
            target=run_event,
            args=(github, llm_client, tmp_path),
            kwargs={"event": event, "run_id": f"run-{index}", "storage": storage},
        )
        for index, event in enumerate(events)
    ]

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    # One extraction and one check: the second run waited, then took both from the stores.
    # Without the lock the second run pays again, or fails on the PRD copy the first run is
    # writing (Windows does not let two threads replace one file at once).
    assert llm_client.call_count == 2
    assert github.created_comment_count == 1
    # The second run updates the same comment and shows the cost of its own run: no call, $0.
    assert len(github.published) == 2
    bodies = [body for _, _, body in github.published]
    assert sum("cost $0.0000" in body for body in bodies) == 1


def test_a_push_during_the_check_publishes_nothing(tmp_path, llm_client, caplog):
    new_head_sha = "c" * 40
    github = make_github(current_head_sha=new_head_sha)

    with caplog.at_level(logging.INFO):
        run_event(github, llm_client, tmp_path)

    assert github.published == []
    assert f"the head moved from {HEAD_SHA} during the check: no result published" in caplog.text


def test_a_problem_comment_of_an_old_head_publishes_nothing(tmp_path, llm_client):
    # The config is broken, so the run stops before it reads the diff: the event names the head.
    github = make_github(config_text="documents: [", current_head_sha="c" * 40)

    run_event(github, llm_client, tmp_path)

    assert github.published == []


def test_a_failed_run_releases_the_lock_for_the_next_one(tmp_path):
    github = make_github()
    storage = make_file_storage(tmp_path)
    storage = replace(storage, pull_request_lock=InProcessPullRequestLock(wait_seconds=0.5))
    failing_client = FakeLLMClient(FULL_ANSWER, error=RuntimeError("provider is down"))

    run_event(github, failing_client, tmp_path, storage=storage)
    # Would wait 0.5 s and publish nothing if the failed run had kept the lock.
    run_event(github, FakeLLMClient(FULL_ANSWER), tmp_path, storage=storage)

    assert len(github.published) == 1


def test_a_wait_over_the_lock_limit_publishes_nothing_and_logs_an_error(
    tmp_path, llm_client, caplog
):
    github = make_github()
    pull_request_lock = InProcessPullRequestLock(wait_seconds=0.05)
    storage = replace(make_file_storage(tmp_path), pull_request_lock=pull_request_lock)
    lock_key = PullRequestLockKey(
        tenant_id=accounting.LOCAL_TENANT_ID,
        repository_id=REPOSITORY_ID,
        pull_request_number=NUMBER,
    )

    # Another run of the same PR holds the lock for longer than this run may wait.
    with pull_request_lock.hold(lock_key):
        run_event(github, llm_client, tmp_path, storage=storage)

    assert github.published == []
    assert llm_client.call_count == 0
    assert "check of octo-org/shop#7 failed, no result published" in caplog.text


def test_a_decision_answer_without_a_check_is_published_after_a_push(tmp_path, llm_client):
    # No linked PRD: the comment only answers the command, so a new head cannot make it stale.
    github = make_github(
        config_text=REGISTERED_CONFIG_TEXT,
        code_change=make_code_change(changed_files=("README.md",)),
        current_head_sha="c" * 40,
    )
    _, storage = make_registered_storage(tmp_path, newest_requirements=FIRST_REQUIREMENTS)
    event = make_comment_event(body="/drift approve pricing REQ-001")

    run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert len(github.published) == 1
    assert "REQ-001" in github.published[0][2]
    assert llm_client.call_count == 0


@pytest.mark.parametrize(
    ("command", "expected_answer"),
    [
        ("/drift approve pricing REQ-002", "Accepted REQ-002 of pricing version 1"),
        ("/drift reject pricing REQ-002", "Marked REQ-002 of pricing version 1 as not a"),
        ("/drift approve pricing REQ-999", "the newest version has no REQ-999"),
    ],
)
def test_a_decision_command_is_answered_after_a_push_during_the_check(
    tmp_path, llm_client, command, expected_answer
):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT, current_head_sha="c" * 40)
    _, storage = make_registered_storage(tmp_path, accepted=FIRST_REQUIREMENTS[:1])
    run_history = RecordingRunHistory()
    storage = replace(storage, run_history=run_history)

    outcome = run_event(
        github, llm_client, tmp_path, event=make_comment_event(body=command), storage=storage
    )

    [(_, _, body)] = github.published
    assert expected_answer in body
    assert "New commits were pushed during the check" in body
    # The result of the old head is neither shown nor kept as the PR's last check.
    assert "| REQ-001 |" not in body
    assert outcome == "skipped"
    [(_, run)] = run_history.runs
    assert (run.outcome, run.document_checks) == ("skipped", [])


@pytest.mark.parametrize(
    ("command", "expected_answer"),
    [
        ("/drift approve pricing REQ-002", "Accepted REQ-002 of pricing version 1"),
        ("/drift approve pricing REQ-999", "the newest version has no REQ-999"),
    ],
)
def test_a_decision_command_is_answered_when_the_llm_fails(tmp_path, command, expected_answer):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    _, storage = make_registered_storage(tmp_path, accepted=FIRST_REQUIREMENTS[:1])
    run_history = RecordingRunHistory()
    storage = replace(storage, run_history=run_history)
    llm_client = FakeLLMClient("", error=LLMProviderError(PROVIDER_ERROR_TEXT, 429))

    outcome = run_event(
        github, llm_client, tmp_path, event=make_comment_event(body=command), storage=storage
    )

    [(_, _, body)] = github.published
    assert expected_answer in body
    assert "The check of this pull request failed" in body
    assert_no_provider_text(body)
    assert outcome == "failed"
    [(_, run)] = run_history.runs
    assert run.error_type == "LLMProviderError"


def test_a_decision_command_is_answered_when_github_fails_before_it(tmp_path, llm_client):
    github = make_github(
        config_text=REGISTERED_CONFIG_TEXT,
        branch_error=CodeHostTemporaryError("GitHub failed; try again later"),
    )
    store, storage = make_registered_storage(tmp_path, accepted=[])
    event = make_comment_event(body="/drift approve pricing")

    outcome = run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert outcome == "failed"
    assert store.saved_decisions == []
    [(_, _, body)] = github.published
    assert "Nothing decided: PRDrift stopped before it reached this command" in body
    assert "GitHub failed" not in body


@pytest.mark.parametrize(
    ("current_head_sha", "expected_reason", "expected_outcome"),
    [
        (HEAD_SHA, ".prdrift.yml", "problem_comment"),
        ("c" * 40, "New commits were pushed during the check", "skipped"),
    ],
)
def test_a_decision_command_with_a_broken_config_says_that_nothing_is_decided(
    tmp_path, llm_client, current_head_sha, expected_reason, expected_outcome
):
    github = make_github(config_text="documents: [", current_head_sha=current_head_sha)
    store, storage = make_registered_storage(tmp_path, accepted=[])
    event = make_comment_event(body="/drift reject pricing REQ-001")

    outcome = run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert outcome == expected_outcome
    assert store.saved_decisions == []
    [(_, _, body)] = github.published
    assert "Nothing decided: PRDrift stopped before it reached this command" in body
    assert expected_reason in body.replace("\\", "")


class BrokenDecisionStore(DecisionStore):
    """A store whose database goes away when a decision is saved."""

    def save_requirement_decisions(self, tenant_id, set_id, decisions, decided_by, source):
        raise RuntimeError("connection to db.internal lost")


def test_a_decision_that_cannot_be_stored_says_to_send_the_command_again(tmp_path, llm_client):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    store, storage = make_registered_storage(tmp_path, accepted=[])
    # The whole database is down, so the id of our last comment cannot be read either.
    storage = replace(
        storage,
        snapshot_store=BrokenDecisionStore(tmp_path, store.review_states),
        pull_request_comments=UnreadableCommentStore(),
    )
    event = make_comment_event(body="/drift approve pricing")

    outcome = run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert outcome == "failed"
    [(_, _, body)] = github.published
    assert "could not store this decision" in body
    assert "Send the command again" in body
    assert "db.internal" not in body


def test_a_decision_answer_that_cannot_be_published_keeps_the_error_of_the_run(tmp_path, caplog):
    github = make_github(
        config_text=REGISTERED_CONFIG_TEXT, publish_error=CodeHostTemporaryError("GitHub is down")
    )
    _, storage = make_registered_storage(tmp_path, accepted=FIRST_REQUIREMENTS[:1])
    run_history = RecordingRunHistory()
    storage = replace(storage, run_history=run_history)
    llm_client = FakeLLMClient("", error=LLMProviderError("provider down", 503))
    event = make_comment_event(body="/drift approve pricing REQ-002")

    outcome = run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert outcome == "failed"
    [(_, run)] = run_history.runs
    assert run.error_type == "LLMProviderError"
    assert "the decision command could not be answered" in caplog.text


class RecordingRunHistory(UnusedRunHistory):
    """Keeps the run records it is given; fails every write when is_broken is set."""

    def __init__(self, is_broken: bool = False) -> None:
        self.runs: list[tuple[str, RunRecord]] = []
        self.is_broken = is_broken

    def save_run(self, tenant_id: str, run: RunRecord) -> None:
        if self.is_broken:
            raise StorageWriteError("database is down")
        self.runs.append((tenant_id, run))

    def save_merge(self, tenant_id: str, merge: PullRequestMerge) -> bool:
        raise AssertionError("a check run must not record a merge")


def run_with_history(github, llm_client, tmp_path, run_history=None, **options):
    if run_history is None:
        run_history = RecordingRunHistory()
    storage = replace(make_file_storage(tmp_path), run_history=run_history)
    run_event(github, llm_client, tmp_path, storage=storage, delivery_id="delivery-1", **options)
    return run_history


def test_a_published_run_is_recorded_with_its_commits_cost_and_trigger(tmp_path):
    github = make_github()

    run_history = run_with_history(github, make_paid_client(), tmp_path)

    [(tenant_id, run)] = run_history.runs
    assert tenant_id == LOCAL_TENANT_ID
    assert run.outcome == "published"
    assert run.error_type is None
    assert run.trigger == "synchronize"
    assert run.delivery_id == "delivery-1"
    assert (run.base_sha, run.head_sha) == (BASE_SHA, HEAD_SHA)
    assert run.diff_characters == len(DIFF)
    assert run.check_prompt_version == PROMPT_VERSION
    assert (run.provider, run.model) == ("anthropic", "claude-opus-5-5")
    assert run.made_llm_call is True
    assert run.cost_usd == pytest.approx(PAID_RUN_COST)
    assert run.started_at <= run.finished_at
    # File storage gives the requirements no stored set, so nothing can point to one.
    assert run.document_checks == []


def test_a_run_record_keeps_the_hash_of_the_diff_never_the_diff(tmp_path, llm_client):
    run_history = run_with_history(make_github(), llm_client, tmp_path)

    [(_, run)] = run_history.runs
    assert len(run.diff_hash) == 64
    assert DIFF not in repr(run)


def test_a_failed_run_is_recorded_with_its_error_type(tmp_path):
    # A valid extraction and an invalid check: the check answer fails pydantic validation.
    run_history = run_with_history(
        make_github(), FakeLLMClient(json.dumps(EXTRACTION_ANSWER)), tmp_path
    )

    [(_, run)] = run_history.runs
    assert run.outcome == "failed"
    assert run.error_type == "ValidationError"
    assert run.made_llm_call is True
    assert run.document_checks == []


def test_a_problem_comment_is_recorded_as_such(tmp_path, llm_client):
    github = make_github(config_text="documents: [")

    run_history = run_with_history(github, llm_client, tmp_path)

    [(_, run)] = run_history.runs
    assert run.outcome == "problem_comment"
    assert run.made_llm_call is False
    assert run.cost_usd == 0.0


def test_a_run_whose_head_moved_is_recorded_as_skipped(tmp_path, llm_client):
    github = make_github(current_head_sha="c" * 40)

    run_history = run_with_history(github, llm_client, tmp_path)

    assert github.published == []
    [(_, run)] = run_history.runs
    assert run.outcome == "skipped"
    assert run.head_sha == HEAD_SHA


def test_a_skipped_run_with_a_failed_code_search_is_recorded_without_an_error(tmp_path):
    # The code search fails, then a push arrives: the outcome is "skipped", not "failed", and the
    # history refuses an error type on it. Without the record the cost of the run would be lost.
    github = make_over_cap_github(current_head_sha="c" * 40)
    run_history = RecordingRunHistory()
    storage = replace(
        make_file_storage(tmp_path),
        code_search=make_code_search_tools(make_embedders=make_failing_search_embedders),
        run_history=run_history,
    )
    paid_client = make_paid_client(answer_text=RETRIEVAL_ANSWER)

    outcome = run_event(github, paid_client, tmp_path, storage=storage)

    assert outcome == "skipped"
    assert github.published == []
    [(_, run)] = run_history.runs
    assert (run.outcome, run.error_type) == ("skipped", None)
    # One extraction and two search query rewrites were paid before the search failed.
    assert run.cost_usd == pytest.approx(3 * compute_one_paid_call_cost())


def test_a_comment_command_is_recorded_with_its_trigger(tmp_path, llm_client):
    run_history = run_with_history(make_github(), llm_client, tmp_path, event=make_comment_event())

    [(_, run)] = run_history.runs
    assert run.trigger == "comment_command"
    assert run.base_sha == BASE_SHA


def test_an_event_that_asks_for_no_check_records_no_run(tmp_path, llm_client):
    github = make_github(code_change=make_code_change(changed_files=("README.md",)))

    run_history = run_with_history(github, llm_client, tmp_path)

    assert run_history.runs == []


def test_a_lost_run_record_is_logged_and_the_comment_stays(tmp_path, llm_client, caplog):
    github = make_github()

    run_with_history(github, llm_client, tmp_path, run_history=RecordingRunHistory(is_broken=True))

    assert len(github.published) == 1
    assert "could not store the run record" in caplog.text


# --- the secret filter (PRD NFR-6) ---

# Built from parts, so that no real-looking key is one literal in the repository.
AWS_KEY_ID = "AKIA" + "Z7QX" + "PLMN" * 3
OTHER_AWS_KEY_ID = "AKIA" + "Q4RT" + "WXYZ" * 3


def make_added_file_section(path, line, is_quoted=False):
    # Git puts a path with a backslash in double quotes.
    quote = '"' if is_quoted else ""
    return (
        f"diff --git {quote}a/{path}{quote} {quote}b/{path}{quote}\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        f"+++ {quote}b/{path}{quote}\n"
        "@@ -0,0 +1 @@\n"
        f"+{line}\n"
    )


def make_secret_github(key_id=AWS_KEY_ID, with_env_file=False):
    """Return a PR that adds a key to src/client.py, and with_env_file also a src/.env."""
    diff = DIFF + make_added_file_section("src/client.py", f'KEY_ID = "{key_id}"')
    changed_files = ["src/pricing.py", "src/client.py"]
    if with_env_file:
        diff += make_added_file_section("src/.env", f"AWS_KEY={key_id}")
        changed_files.append("src/.env")
    return make_github(code_change=make_code_change(diff=diff, changed_files=tuple(changed_files)))


def test_a_secret_in_the_diff_is_masked_and_counted_in_the_comment(tmp_path, llm_client):
    github = make_secret_github(with_env_file=True)

    run_event(github, llm_client, tmp_path)

    body = github.published[0][2]
    assert "1 secret was masked in the diff before analysis." in body
    assert "Skipped as secret stores, never sent for analysis: src/.env." in body
    assert AWS_KEY_ID not in body
    assert "| REQ-001 | DONE |" in body
    check_prompt = llm_client.prompts[-1]
    assert '+KEY_ID = "[REDACTED:aws_access_key_id]"' in check_prompt
    assert "src/.env" not in check_prompt
    assert all(AWS_KEY_ID not in prompt for prompt in llm_client.prompts)


def test_a_pull_request_of_only_a_secret_store_sends_nothing(tmp_path, llm_client):
    diff = make_added_file_section("src/.env", f"AWS_KEY={AWS_KEY_ID}")
    github = make_github(code_change=make_code_change(diff=diff, changed_files=("src/.env",)))

    run_event(github, llm_client, tmp_path)

    assert llm_client.call_count == 0
    body = github.published[0][2]
    assert "check not run" in body
    assert "every file this pull request changed is a secret store (src/.env)" in body
    assert AWS_KEY_ID not in body


def test_the_size_limit_reads_the_raw_diff_and_a_secret_store_is_never_read(tmp_path):
    # Filtered, this diff would fit: the large .env section is dropped. The limit is checked
    # first, so the filter's regular expressions never read more than the limit; the PR is then
    # read file by file, and the secret store is neither read nor sent.
    large_env_line = "X=" + "a" * MAX_DIFF_CHARACTERS
    diff = DIFF + make_added_file_section("src/.env", large_env_line)
    github = make_over_cap_github(diff=diff, changed_files=("src/pricing.py", "src/.env"))
    llm_client = FakeLLMClient(RETRIEVAL_ANSWER)

    run_event(github, llm_client, tmp_path)

    body = github.published[0][2]
    assert "This diff has" in body
    assert "Skipped as secret stores, never sent for analysis: src/.env." in body
    assert (REPOSITORY, "src/.env", HEAD_SHA) not in github.file_requests
    assert all("a" * 1000 not in prompt for prompt in llm_client.prompts)


def test_a_pull_request_over_the_limit_of_only_secret_stores_checks_nothing(tmp_path, llm_client):
    diff = make_added_file_section("src/.env", "X=" + "a" * MAX_DIFF_CHARACTERS)
    github = make_over_cap_github(diff=diff, changed_files=("src/.env",))

    run_history = run_with_history(github, llm_client, tmp_path)

    assert (
        "every file this pull request changed is a secret store (src/.env)"
        in (github.published[0][2])
    )
    assert llm_client.call_count == 0
    # Nothing was checked, so the run is not recorded with the retrieved-code prompt.
    [(_, run)] = run_history.runs
    assert run.check_prompt_version == PROMPT_VERSION


def test_files_the_noise_filter_drops_are_never_read_over_the_limit(tmp_path):
    # The PR is read file by file at its head commit, but only the files the filter kept: a lock
    # file, generated output and an ignored path are never read, chunked or embedded.
    diff = (
        LOCK_FILE_SECTION
        + make_added_file_section("static/app.min.js", "var a=1;")
        + IGNORED_CAP_SECTION
        + OVER_CAP_DIFF
    )
    github = make_over_cap_github(
        diff=diff,
        changed_files=("src/yarn.lock", "static/app.min.js", "src/legacy/cap.py", "src/pricing.py"),
        config_text=CONFIG_TEXT + "ignored_paths: ['src/legacy/**']\n",
    )

    run_event(github, FakeLLMClient(RETRIEVAL_ANSWER), tmp_path)

    head_reads = [path for _, path, ref in github.file_requests if ref == HEAD_SHA]
    assert head_reads == ["src/pricing.py"]


def test_two_diffs_that_differ_only_in_a_secret_share_one_cache_entry(tmp_path, llm_client):
    # The key is made from the filtered diff, so the raw one is never needed for a cache hit.
    run_event(make_secret_github(key_id=AWS_KEY_ID), llm_client, tmp_path)
    calls_after_first_run = llm_client.call_count

    run_event(make_secret_github(key_id=OTHER_AWS_KEY_ID), llm_client, tmp_path)

    assert llm_client.call_count == calls_after_first_run


def test_the_run_history_keeps_the_masked_counts_and_never_the_value(tmp_path, llm_client):
    run_history = run_with_history(make_secret_github(with_env_file=True), llm_client, tmp_path)

    [(_, run)] = run_history.runs
    assert run.masked_secret_counts == {"aws_access_key_id": 1}
    assert AWS_KEY_ID not in repr(run)


def test_a_run_with_no_secret_records_empty_counts(tmp_path, llm_client):
    run_history = run_with_history(make_github(), llm_client, tmp_path)

    [(_, run)] = run_history.runs
    assert run.masked_secret_counts == {}


# Requirements whose quote is not in the PRD (PRD F-09).
ANSWER_WITH_AN_INVENTED_QUOTE = json.dumps(
    {
        "requirements": [
            *EXTRACTION_ANSWER["requirements"],
            {"text": INVENTED.text, "quote": INVENTED.quote, "category": "functional"},
        ]
    }
    | CHECK_ANSWER
)
ANSWER_WITH_ONLY_INVENTED_QUOTES = json.dumps(
    {
        "requirements": [
            {"text": INVENTED.text, "quote": INVENTED.quote, "category": "functional"},
        ]
    }
    | CHECK_ANSWER
)


def test_file_storage_never_checks_an_invented_quote(tmp_path):
    llm_client = FakeLLMClient(ANSWER_WITH_AN_INVENTED_QUOTE)
    github = make_github()

    run_event(github, llm_client, tmp_path)

    _, check_prompt = llm_client.prompts
    assert "The discount is capped at 50." in check_prompt
    assert "Refunds" not in check_prompt
    body = github.published[0][2]
    assert "| REQ-001 | DONE |" in body
    assert "##### Quote not in the PRD" in body
    assert "- REQ-003: Refunds take 3 days." in body


def test_file_storage_with_only_invented_quotes_makes_no_check_call(tmp_path):
    llm_client = FakeLLMClient(ANSWER_WITH_ONLY_INVENTED_QUOTES)
    github = make_github()

    run_event(github, llm_client, tmp_path)

    # The extraction only.
    assert llm_client.call_count == 1
    body = github.published[0][2]
    assert "Not checked: the PRD does not have the quote of any requirement" in body
    assert "None found." not in body


def test_a_registered_document_without_decisions_kept_leaves_an_invented_quote_out(
    tmp_path, llm_client
):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    _, storage = make_registered_storage(
        tmp_path,
        accepted=[],
        newest_requirements=[*FIRST_REQUIREMENTS, INVENTED],
        store_class=FileStoreWithRegisteredDocuments,
    )

    run_event(github, llm_client, tmp_path, storage=storage)

    [check_prompt] = llm_client.prompts
    assert "Refunds" not in check_prompt
    assert "- REQ-003: Refunds take 3 days." in github.published[0][2]


def test_an_invented_quote_accepted_before_is_not_checked_and_costs_no_call(tmp_path, llm_client):
    # Stored and accepted before this rule existed: the review runs on every read.
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    _, storage = make_registered_storage(
        tmp_path, accepted=[INVENTED], newest_requirements=[INVENTED]
    )

    run_event(github, llm_client, tmp_path, storage=storage)

    assert llm_client.call_count == 0
    body = github.published[0][2]
    assert "Not checked: the PRD does not have the quote of any requirement" in body
    assert "- REQ-003: Refunds take 3 days." in body


def test_approve_without_ids_skips_an_invented_quote(tmp_path, llm_client):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    store, storage = make_registered_storage(
        tmp_path, accepted=[], newest_requirements=[*FIRST_REQUIREMENTS, INVENTED]
    )
    event = make_comment_event(body="/drift approve pricing")

    run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert [decision[1] for decision in store.saved_decisions] == ["REQ-001", "REQ-002"]
    [check_prompt] = llm_client.prompts
    assert "Refunds" not in check_prompt


def test_approve_by_id_refuses_an_invented_quote_and_keeps_the_check(tmp_path, llm_client):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    store, storage = make_registered_storage(
        tmp_path,
        accepted=FIRST_REQUIREMENTS[:1],
        newest_requirements=[*FIRST_REQUIREMENTS, INVENTED],
    )
    event = make_comment_event(body="/drift approve pricing REQ-002 REQ-003")

    run_event(github, llm_client, tmp_path, event=event, storage=storage)

    # Like an unknown id: the whole command is refused, so nothing is accepted by half.
    assert store.saved_decisions == []
    body = github.published[0][2]
    assert "Nothing decided: pricing: cannot accept REQ-003: the quote is not in the PRD" in body
    assert "| REQ-001 | DONE |" in body


def test_an_invented_quote_can_be_rejected_by_its_id(tmp_path, llm_client):
    github = make_github(config_text=REGISTERED_CONFIG_TEXT)
    store, storage = make_registered_storage(
        tmp_path, newest_requirements=[*FIRST_REQUIREMENTS, INVENTED]
    )
    event = make_comment_event(body="/drift reject pricing REQ-003 the AI invented it")

    run_event(github, llm_client, tmp_path, event=event, storage=storage)

    assert [decision[1:3] for decision in store.saved_decisions] == [
        ("REQ-003", "not_a_requirement")
    ]
    body = github.published[0][2]
    assert "Marked REQ-003 of pricing version 2 as not a requirement" in body
    assert "Quote not in the PRD" not in body
