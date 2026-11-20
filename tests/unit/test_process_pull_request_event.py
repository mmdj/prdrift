"""The whole path from a GitHub event to the PR comment, with fakes only."""

import json
import logging
from dataclasses import replace

import pytest

from prdrift.adapters.documents.snapshot_readers import SNAPSHOT_READERS
from prdrift.adapters.storage.local_files import LocalFileStore, get_check_cache_path
from prdrift.application import accounting
from prdrift.application.accounting import read_ledger
from prdrift.application.check_pr import MAX_DIFF_CHARACTERS
from prdrift.application.diff_source import (
    CodeHostSetupError,
    CodeHostTemporaryError,
    DiffTooLargeError,
    UnusableFileError,
)
from prdrift.application.ingest_webhook import (
    WebhookStorage,
    make_check_cache_key,
    process_pull_request_event,
)
from prdrift.application.snapshot_store import DocumentKey, RegisteredDocument, RepositoryKey
from prdrift.application.webhook_events import IssueCommentEvent, PullRequestEvent
from prdrift.domain.cost import compute_cost_usd
from prdrift.domain.models import CodeChange
from prdrift.domain.pull_request_comment import PULL_REQUEST_COMMENT_MARKER
from tests.fakes import FakeGitHubClient, FakeLLMClient, make_requirement

REPOSITORY = "octo-org/shop"
REPOSITORY_ID = 1296269
NUMBER = 7
BASE_SHA = "b" * 40
HEAD_SHA = "a" * 40
RUN_ID = "run-123"
CONFIG_PATH = ".prdrift.yml"
PRD_PATH = "docs/pricing.md"
SECOND_PRD_PATH = "docs/checkout.md"
PRD_TEXT = "# Pricing\n\nOrders of 100 or more get 10% off.\n\nThe discount is capped at 50.\n"
SECOND_PRD_TEXT = "# Checkout\n\nCheckout shows the discount.\n"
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


def make_comment_event(author_association="MEMBER"):
    return IssueCommentEvent.model_validate(
        {
            "action": "created",
            "repository": {"id": REPOSITORY_ID, "full_name": REPOSITORY},
            "issue": {"number": NUMBER, "pull_request": {"url": "https://x"}},
            "comment": {"body": "/drift check", "author_association": author_association},
        }
    )


def make_code_change(diff=DIFF, changed_files=("src/pricing.py",)):
    return CodeChange(
        base_ref="main",
        head_ref="feature",
        merge_base_sha=BASE_SHA,
        head_sha=HEAD_SHA,
        changed_files=changed_files,
        diff=diff,
    )


def make_github(config_text=CONFIG_TEXT, **fields):
    files = {(PRD_PATH, BASE_SHA): PRD_TEXT, (SECOND_PRD_PATH, BASE_SHA): SECOND_PRD_TEXT}
    if config_text is not None:
        files[(CONFIG_PATH, BASE_SHA)] = config_text
    fields.setdefault("code_change", make_code_change())
    return FakeGitHubClient(files=files, **fields)


def make_file_storage(data_dir):
    local_store = LocalFileStore(data_dir)
    return WebhookStorage(
        snapshot_store=local_store,
        snapshot_readers=SNAPSHOT_READERS,
        save_source_document=local_store.save_source_document,
        load_cached_check_result=local_store.load_cached_check_result,
        save_cached_check_result=local_store.save_cached_check_result,
        data_dir=data_dir,
    )


def run_event(github, llm_client, data_dir, event=None, run_id=RUN_ID, storage=None, **options):
    if event is None:
        event = make_pull_request_event()
    if storage is None:
        storage = make_file_storage(data_dir)
    process_pull_request_event(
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
def llm_client():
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


def make_paid_client(input_tokens: int | None = 1000, output_tokens: int | None = 100):
    """Return a fake on a paid model: extraction and check each cost the same."""
    return FakeLLMClient(
        FULL_ANSWER,
        provider="anthropic",
        model="claude-opus-5-5",
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )


# One extraction and one check, each with 1000 input and 100 output tokens.
PAID_RUN_COST = 2 * compute_cost_usd("anthropic", "claude-opus-5-5", 1000, 100)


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

    ledger_cost = sum(entry.cost_usd for entry in read_ledger(tmp_path / "ledger.jsonl"))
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
def test_every_part_of_the_cache_key_changes_the_key(changed_part, monkeypatch):
    parts = {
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
        monkeypatch.setattr("prdrift.application.ingest_webhook.LOCAL_TENANT_ID", "another-company")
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

    assert make_check_cache_key(**parts) != first_key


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
    def fail_to_save(*arguments):
        raise OSError("disk full")

    storage = replace(make_file_storage(tmp_path), save_cached_check_result=fail_to_save)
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


def test_draft_does_nothing_at_all(tmp_path, llm_client):
    github = make_github()

    run_event(github, llm_client, tmp_path, event=make_pull_request_event(draft=True))

    assert github.published == []
    assert github.file_requests == []
    assert github.change_requests == []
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


def test_comment_command_reads_the_base_commit_from_the_pull_request(tmp_path, llm_client):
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
    assert github.change_requests == []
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
    assert "failed, nothing published" in caplog.text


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
    assert "failed, nothing published" in caplog.text


def test_publish_error_is_logged_and_does_not_raise(tmp_path, llm_client, caplog):
    github = make_github(publish_error=CodeHostTemporaryError("GitHub failed; try again later"))

    run_event(github, llm_client, tmp_path)

    assert "failed, nothing published" in caplog.text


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
    assert "not found in the base commit" in body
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
    assert "failed, nothing published" in caplog.text
    assert llm_client.call_count == 0


def test_diff_too_large_gives_a_comment_and_no_llm_call(tmp_path, llm_client):
    github = make_github(change_error=DiffTooLargeError("octo-org/shop#7: the PR is skipped"))

    run_event(github, llm_client, tmp_path)

    assert "the PR is skipped" in github.published[0][2]
    assert llm_client.call_count == 0


def test_diff_over_the_limit_gives_a_comment_and_no_llm_call(tmp_path, llm_client):
    long_diff = DIFF + "+" * (MAX_DIFF_CHARACTERS - len(DIFF) + 1)
    github = make_github(code_change=make_code_change(diff=long_diff))

    run_event(github, llm_client, tmp_path)

    assert len(github.published) == 1
    body = github.published[0][2]
    assert "check not run" in body
    assert f"more than the limit of {MAX_DIFF_CHARACTERS}" in body
    assert llm_client.call_count == 0


def test_diff_of_exactly_the_limit_is_checked(tmp_path, llm_client):
    long_diff = DIFF + "+" * (MAX_DIFF_CHARACTERS - len(DIFF))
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


class RegisteredDocumentStore(LocalFileStore):
    """The file store plus documents registered by name, kept the way the Postgres store keeps them.

    It also records the document of every save.
    """

    def __init__(self, data_dir, registered_documents):
        super().__init__(data_dir)
        self.registered_documents = registered_documents
        self.saved_documents = []

    def load_registered_document(self, tenant_id, name):
        self.refuse_other_tenant(tenant_id)
        return self.registered_documents.get(name)

    def save_ingest_result(self, tenant_id, document, snapshot, requirement_set):
        self.saved_documents.append(document)
        return super().save_ingest_result(tenant_id, document, snapshot, requirement_set)


def make_registered_storage(tmp_path):
    prd_copy = tmp_path / "pricing.md"
    prd_copy.write_text(PRD_TEXT, encoding="utf-8")
    registered_document = RegisteredDocument(
        snapshot=SNAPSHOT_READERS[".md"](prd_copy),
        requirements=[
            make_requirement("REQ-001", quote="Orders of 100 or more get 10% off."),
            make_requirement("REQ-002", quote="The discount is capped at 50.", category="limit"),
        ],
    )
    data_dir = tmp_path / "data"
    store = RegisteredDocumentStore(data_dir, {"pricing": registered_document})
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
