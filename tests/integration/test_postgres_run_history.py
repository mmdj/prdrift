"""The run history on a real PostgreSQL: runs, their statuses with evidence, cache hits, merges.

The webhook path runs with every store in the database, as with PRDRIFT_STORAGE=postgres, and the
tests read the tables back with SQL, the way a person checks a run (docs/db_schema_draft.md
§2.7-§2.9, §2.16).
"""

import json
import logging
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Connection, text

from prdrift.adapters.storage.postgres import PostgresSnapshotStore
from prdrift.adapters.storage.postgres_records import (
    PostgresCheckCache,
    PostgresLedger,
    PostgresPullRequestCommentStore,
    PostgresRunHistory,
    PostgresSearchQueryCache,
)
from prdrift.application.accounting import LOCAL_TENANT_ID
from prdrift.application.ingest_webhook import WebhookStorage
from prdrift.application.run_history import DocumentCheckRecord, PullRequestMerge, RunRecord
from prdrift.domain.models import CheckResult, RequirementStatus
from tests.fakes import FakeGitHubClient, FakeLLMClient
from tests.unit.test_process_pull_request_event import (
    CONFIG_TEXT,
    DIFF,
    EXTRACTION_ANSWER,
    FULL_ANSWER,
    IGNORED_CAP_SECTION,
    PRD_PATH,
    REPOSITORY_KEY,
    RETRIEVAL_ANSWER,
    make_code_change,
    make_code_search_tools,
    make_comment_event,
    make_failing_search_embedders,
    make_file_storage,
    make_github,
    make_over_cap_github,
    run_event,
)

RUN_TABLES = ("analysis_runs", "run_document_checks", "requirement_statuses", "pull_request_merges")


def make_postgres_storage(connection, tmp_path):
    # Every store in the database; only the PRD copies stay files (draft decision D-10).
    return replace(
        make_file_storage(tmp_path / "data"),
        snapshot_store=PostgresSnapshotStore(connection),
        check_cache=PostgresCheckCache(connection),
        ledger=PostgresLedger(connection),
        pull_request_comments=PostgresPullRequestCommentStore(connection),
        run_history=PostgresRunHistory(connection),
    )


def make_paid_client(answer_text=FULL_ANSWER):
    return FakeLLMClient(
        answer_text,
        provider="anthropic",
        model="claude-opus-5-5",
        input_tokens=1000,
        output_tokens=100,
    )


def run_and_return_id(github, llm_client, tmp_path, storage, **options):
    # The run id is a uuid in the tables, so the tests make real ones.
    run_id = uuid.uuid4().hex
    run_event(github, llm_client, tmp_path, run_id=run_id, storage=storage, **options)
    return run_id


def read_run(connection, run_id):
    return (
        connection.execute(
            text("SELECT * FROM analysis_runs WHERE run_id = :run_id"), {"run_id": run_id}
        )
        .mappings()
        .one()
    )


def read_statuses(connection, run_id):
    query = text(
        "SELECT r.req_id, s.status, s.diff_quote, c.from_cache "
        "FROM requirement_statuses s "
        "JOIN run_document_checks c ON c.id = s.run_document_check_id "
        "JOIN requirements r ON r.id = s.requirement_id "
        "WHERE c.run_id = :run_id ORDER BY r.req_id"
    )
    return [tuple(row) for row in connection.execute(query, {"run_id": run_id})]


@pytest.fixture
def approved_storage(
    connection: Connection, tmp_path: Path
) -> tuple[FakeGitHubClient, WebhookStorage, str]:
    """Return the storage and the id of a run that checked the PR after the PM approved it."""
    github = make_github()
    storage = make_postgres_storage(connection, tmp_path)
    # The first push extracts the list; nothing is accepted yet, so nothing is checked.
    run_and_return_id(github, make_paid_client(), tmp_path, storage)
    approve_event = make_comment_event(body=f"/drift approve {PRD_PATH}")
    checked_run_id = run_and_return_id(
        github, make_paid_client(), tmp_path, storage, event=approve_event
    )
    return github, storage, checked_run_id


def test_a_published_run_keeps_its_statuses_with_the_quote_and_the_cost_of_its_calls(
    connection, tmp_path, approved_storage
):
    _, _, run_id = approved_storage

    run = read_run(connection, run_id)
    assert run["outcome"] == "published"
    assert run["trigger"] == "decision_command"
    assert run["made_llm_call"] is True
    assert run["error_type"] is None
    # The cost of the run is the sum of its rows in the ledger.
    ledger_cost = connection.execute(
        text("SELECT SUM(cost_usd) FROM llm_calls WHERE run_id = :run_id"), {"run_id": run_id}
    ).scalar_one()
    assert run["cost_usd"] == ledger_cost
    assert ledger_cost > 0
    assert read_statuses(connection, run_id) == [
        ("REQ-001", "DONE", "return total * 0.9", False),
        ("REQ-002", "MISSING", None, False),
    ]


def test_a_not_verified_status_is_stored_like_the_others(connection, tmp_path):
    # ADR-0015: the cap may sit in the ignored file, so REQ-002 is NOT_VERIFIED, not MISSING.
    github = make_github(
        config_text=CONFIG_TEXT + "ignored_paths: ['src/legacy/**']\n",
        code_change=make_code_change(
            diff=DIFF + IGNORED_CAP_SECTION,
            changed_files=("src/pricing.py", "src/legacy/cap.py"),
        ),
    )
    storage = make_postgres_storage(connection, tmp_path)
    run_and_return_id(github, make_paid_client(), tmp_path, storage)
    approve_event = make_comment_event(body=f"/drift approve {PRD_PATH}")

    run_id = run_and_return_id(github, make_paid_client(), tmp_path, storage, event=approve_event)

    assert read_statuses(connection, run_id) == [
        ("REQ-001", "DONE", "return total * 0.9", False),
        ("REQ-002", "NOT_VERIFIED", None, False),
    ]


def test_a_cache_hit_is_recorded_with_from_cache_and_no_llm_call(
    connection, tmp_path, approved_storage
):
    github, storage, _ = approved_storage
    llm_client = make_paid_client()

    run_id = run_and_return_id(github, llm_client, tmp_path, storage, event=make_comment_event())

    assert llm_client.call_count == 0
    run = read_run(connection, run_id)
    assert run["trigger"] == "comment_command"
    assert run["made_llm_call"] is False
    assert run["cost_usd"] == 0
    assert [status[3] for status in read_statuses(connection, run_id)] == [True, True]


def test_a_failed_run_has_its_error_type_and_no_statuses(connection, tmp_path, approved_storage):
    github, storage, _ = approved_storage
    # A new diff misses the cache, and the check answer fails validation.
    github.code_change = make_code_change(diff=DIFF + "+    log(total)\n")
    broken_client = make_paid_client(answer_text=json.dumps(EXTRACTION_ANSWER))

    run_id = run_and_return_id(github, broken_client, tmp_path, storage)

    run = read_run(connection, run_id)
    assert run["outcome"] == "failed"
    assert run["error_type"] == "ValidationError"
    assert run["made_llm_call"] is True
    checks = connection.execute(
        text("SELECT count(*) FROM run_document_checks WHERE run_id = :run_id"),
        {"run_id": run_id},
    ).scalar_one()
    assert checks == 0


def test_a_skipped_run_with_a_failed_code_search_keeps_its_cost(connection, tmp_path):
    # The code search fails and a push arrives during the run: the table refuses an error type on
    # a run that is not "failed", and the paid extraction must still be in the history.
    storage = replace(
        make_postgres_storage(connection, tmp_path),
        code_search=make_code_search_tools(make_embedders=make_failing_search_embedders),
    )
    github = make_over_cap_github(current_head_sha="c" * 40)

    # The first push only extracts the list, which then waits for the PM.
    run_and_return_id(make_github(), make_paid_client(), tmp_path, storage)
    approve_event = make_comment_event(body=f"/drift approve {PRD_PATH}")
    run_id = run_and_return_id(
        github, make_paid_client(RETRIEVAL_ANSWER), tmp_path, storage, event=approve_event
    )

    run = read_run(connection, run_id)
    assert (run["outcome"], run["error_type"]) == ("skipped", None)
    assert run["made_llm_call"] is True
    assert run["cost_usd"] > 0
    # The run shows no result, but the author of the command still gets the answer.
    [(_, _, body)] = github.published
    assert "Accepted REQ-001, REQ-002" in body
    assert "New commits were pushed during the check" in body


def test_no_column_of_the_history_holds_the_diff(connection, approved_storage):
    # Every row of the history tables as JSON text: the whole diff and its unquoted lines are not
    # there, only the hash, the size and the quoted evidence line (NFR-7).
    stored_text = " ".join(
        row_text
        for table in RUN_TABLES
        for row_text in connection.execute(text(f"SELECT row_to_json(t)::text FROM {table} t"))
        .scalars()
        .all()
    )
    assert "return total * 0.9" in stored_text
    assert DIFF not in stored_text
    assert "diff --git" not in stored_text
    assert "def price(total)" not in stored_text


def test_a_merged_pull_request_gets_one_row(connection):
    run_history = PostgresRunHistory(connection)
    merge = PullRequestMerge(
        repository=REPOSITORY_KEY,
        pull_request_number=7,
        merged_at=datetime(2026, 11, 23, 10, 0, tzinfo=UTC),
        merge_commit_sha="c" * 40,
    )

    assert run_history.save_merge("local", merge) is True
    assert run_history.save_merge("local", merge) is False

    rows = connection.execute(
        text("SELECT pull_request_number, merge_commit_sha, merged_at FROM pull_request_merges")
    ).all()
    assert [tuple(row) for row in rows] == [(7, "c" * 40, merge.merged_at)]


def test_one_prd_named_twice_in_the_config_gives_one_document_check(connection, tmp_path):
    # Two entries with other paths name the same file: one set, one check, one row.
    config_text = (
        f"documents:\n  - prd: {PRD_PATH}\n    paths: ['src/**']\n"
        f"  - prd: {PRD_PATH}\n    paths: ['src/pricing.py']\n"
    )
    github = make_github(config_text=config_text)
    storage = make_postgres_storage(connection, tmp_path)
    run_and_return_id(github, make_paid_client(), tmp_path, storage)
    approve_event = make_comment_event(body=f"/drift approve {PRD_PATH}")

    run_id = run_and_return_id(github, make_paid_client(), tmp_path, storage, event=approve_event)

    assert read_run(connection, run_id)["outcome"] == "published"
    checks = connection.execute(
        text("SELECT count(*) FROM run_document_checks WHERE run_id = :run_id"),
        {"run_id": run_id},
    ).scalar_one()
    assert checks == 1
    assert len(read_statuses(connection, run_id)) == 2


def make_published_run(run_id, document_checks):
    now = datetime.now(UTC)
    return RunRecord(
        run_id=run_id,
        repository=REPOSITORY_KEY,
        pull_request_number=7,
        trigger="comment_command",
        delivery_id=None,
        base_sha="b" * 40,
        head_sha="a" * 40,
        diff_hash="0" * 64,
        diff_characters=10,
        masked_secret_counts={},
        check_prompt_version="v1",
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


def test_a_status_of_a_requirement_outside_the_checked_set_is_left_out(
    connection, tmp_path, caplog
):
    # An accepted requirement the newest extraction lost is checked, but the set has no row for it.
    caplog.set_level(logging.INFO)
    storage = make_postgres_storage(connection, tmp_path)
    run_and_return_id(make_github(), make_paid_client(), tmp_path, storage)
    set_id = connection.execute(text("SELECT max(id) FROM requirement_sets")).scalar_one()
    check_result = CheckResult(
        statuses=[
            RequirementStatus(req_id="REQ-001", status="DONE", reason="Applied."),
            RequirementStatus(req_id="REQ-999", status="DONE", reason="Lost from the set."),
        ],
        undocumented_behaviour=[],
    )
    document_check = DocumentCheckRecord(
        requirement_set_id=set_id, cache_key="1" * 64, from_cache=False, check_result=check_result
    )
    run_id = uuid.uuid4().hex

    PostgresRunHistory(connection).save_run("local", make_published_run(run_id, [document_check]))

    assert read_run(connection, run_id)["outcome"] == "published"
    assert [status[0] for status in read_statuses(connection, run_id)] == ["REQ-001"]
    assert "REQ-999 is not in requirement set" in caplog.text


def test_a_run_keeps_its_masked_secret_counts(connection):
    run_id = uuid.uuid4().hex
    run = replace(make_published_run(run_id, []), masked_secret_counts={"aws_access_key_id": 2})

    PostgresRunHistory(connection).save_run("local", run)

    assert read_run(connection, run_id)["masked_secret_counts"] == {"aws_access_key_id": 2}


def test_a_webhook_run_without_secrets_stores_empty_counts(connection, tmp_path):
    storage = make_postgres_storage(connection, tmp_path)

    run_id = run_and_return_id(make_github(), make_paid_client(), tmp_path, storage)

    assert read_run(connection, run_id)["masked_secret_counts"] == {}


def save_run_of_another_pull_request(connection, statuses):
    """Store a published run of PR 9 that checked the same set, with these statuses."""
    set_id = connection.execute(text("SELECT MAX(id) FROM requirement_sets")).scalar_one()
    now = datetime.now(UTC)
    PostgresRunHistory(connection).save_run(
        LOCAL_TENANT_ID,
        RunRecord(
            run_id=uuid.uuid4().hex,
            repository=REPOSITORY_KEY,
            pull_request_number=9,
            trigger="synchronize",
            delivery_id=None,
            base_sha="b" * 40,
            head_sha="c" * 40,
            diff_hash="d" * 64,
            diff_characters=10,
            masked_secret_counts={},
            check_prompt_version="v5",
            provider="ollama",
            model="fake-model",
            outcome="published",
            error_type=None,
            made_llm_call=True,
            cost_usd=None,
            started_at=now,
            finished_at=now,
            document_checks=[
                DocumentCheckRecord(
                    requirement_set_id=set_id,
                    cache_key="e" * 64,
                    from_cache=False,
                    check_result=CheckResult(statuses=statuses, undocumented_behaviour=[]),
                )
            ],
        ),
    )


def test_the_comment_checklist_shows_the_run_itself_and_other_prs_in_place(
    connection, tmp_path, approved_storage
):
    github, storage, _ = approved_storage
    first_body = github.published[-1][2]
    # The run that checked after the approval shows its own statuses before it is stored.
    assert "<details><summary>Requirements checklist (docs/pricing.md v1)</summary>" in first_body
    assert r"| DONE | return total \* 0.9 | PR #7 (not merged)," in first_body
    assert "| MISSING |  | PR #7 (not merged)," in first_body

    # A plain check first: the comment above answered the approval, so its text differs anyway.
    run_and_return_id(github, make_paid_client(), tmp_path, storage, event=make_comment_event())
    # Another PR then finds REQ-002 done; this PR's next check is a cache hit with the same result.
    save_run_of_another_pull_request(
        connection,
        [RequirementStatus(req_id="REQ-002", status="DONE", reason="Capped.", diff_quote="min(")],
    )
    created_before = github.created_comment_count
    run_and_return_id(github, make_paid_client(), tmp_path, storage, event=make_comment_event())

    second_body = github.published[-1][2]
    assert "| DONE | min( | PR #9 (not merged)," in second_body
    # Only the checklist changed, so the comment is updated in place, not posted anew (ADR-0020).
    assert github.created_comment_count == created_before


def test_a_run_over_the_size_cap_keeps_its_selection_and_reuses_each_answer(connection, tmp_path):
    # The whole path on Postgres: the search queries, the answers per requirement, the run with
    # the v5 prompt and the selection of each requirement's code, without the code.
    github = make_over_cap_github()
    storage = replace(
        make_postgres_storage(connection, tmp_path),
        code_search=make_code_search_tools(cache=PostgresSearchQueryCache(connection)),
    )
    run_and_return_id(github, make_paid_client(RETRIEVAL_ANSWER), tmp_path, storage)
    approve_event = make_comment_event(body=f"/drift approve {PRD_PATH}")

    checked_run_id = run_and_return_id(
        github, make_paid_client(RETRIEVAL_ANSWER), tmp_path, storage, event=approve_event
    )

    assert read_run(connection, checked_run_id)["check_prompt_version"] == "v5"
    assert read_statuses(connection, checked_run_id) == [
        ("REQ-001", "DONE", "return total * 0.9", False),
        ("REQ-002", "MISSING", None, False),
    ]
    code_selection = connection.execute(
        text("SELECT code_selection FROM run_document_checks WHERE run_id = :run_id"),
        {"run_id": checked_run_id},
    ).scalar_one()
    assert set(code_selection) == {"REQ-001", "REQ-002"}
    [chunk_record] = code_selection["REQ-001"]
    assert (chunk_record["path"], chunk_record["start_line"]) == ("src/pricing.py", 1)
    assert "total * 0.9" not in json.dumps(code_selection)
    query_count = connection.execute(text("SELECT count(*) FROM search_queries")).scalar_one()
    assert query_count == 2

    second_client = make_paid_client(RETRIEVAL_ANSWER)
    second_run_id = run_and_return_id(
        github, second_client, tmp_path, storage, event=make_comment_event()
    )

    assert second_client.call_count == 0
    assert [status[3] for status in read_statuses(connection, second_run_id)] == [True, True]


def test_a_whole_diff_check_keeps_no_selection(connection, approved_storage):
    _, _, run_id = approved_storage

    code_selection = connection.execute(
        text("SELECT code_selection FROM run_document_checks WHERE run_id = :run_id"),
        {"run_id": run_id},
    ).scalar_one()

    assert code_selection is None
