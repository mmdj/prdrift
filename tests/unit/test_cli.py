import io
import json
import logging
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.exc import OperationalError, ProgrammingError

from prdrift import config
from prdrift.adapters.storage.local_files import LocalFileStore
from prdrift.adapters.storage.pull_request_locks import InProcessPullRequestLock
from prdrift.adapters.trackers import jira
from prdrift.application import accounting
from prdrift.application.accounting import (
    LEDGER_FILE_NAME,
    LOCAL_TENANT_ID,
    JsonLinesLedger,
    LedgerEntry,
    append_ledger_entry,
)
from prdrift.application.llm_client import LLMAnswer, LLMResponseError, LLMTimeoutError
from prdrift.application.pull_request_lock import DocumentLockKey
from prdrift.application.snapshot_store import (
    DecisionSource,
    DocumentKey,
    DocumentReviewState,
    StoredRequirementSet,
)
from prdrift.domain.cost import compute_cost_usd
from prdrift.domain.models import CodeChange, Decision, RequirementDecision, Snapshot
from prdrift.entrypoints import cli
from tests.fakes import FakeLLMClient, UnusedSnapshotStore, make_requirement
from tests.unit.test_living_checklist import (
    BIG_ORDERS,
    StatusHistory,
    VersionStore,
    accept,
    judge,
    make_state,
)

PRD_TEXT = "# Discounts\n\n- Orders of 100 or more get a 10% discount.\n"
DIFF_TEXT = "+    if total >= 100:\n+        rate = 0.10\n"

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
CHECK_ANSWER = json.dumps(
    {
        "statuses": [
            {
                "req_id": "REQ-001",
                "status": "DONE",
                "reason": "The rate is 10% from 100.",
                "diff_quote": "rate = 0.10",
            }
        ],
        "undocumented_behaviour": [],
    }
)


class ScriptedLLMClient(FakeLLMClient):
    """A fake that gives the next answer from a list on every call: extraction, then check."""

    def __init__(self, answer_texts: list[str], **fake_options: Any) -> None:
        super().__init__(answer_texts[0], **fake_options)
        self.answer_texts = answer_texts

    def ask_for_json(self, prompt: str, json_schema: dict[str, Any]) -> LLMAnswer:
        self.answer_text = self.answer_texts[self.call_count]
        return super().ask_for_json(prompt, json_schema)


@pytest.fixture
def data_dir() -> Path:
    """The temporary data folder that tests/conftest.py set for this test."""
    return config.DATA_DIR


def use_fake_client(monkeypatch, fake_client):
    # cli.py did "from ... import make_llm_client", so the name to replace lives in cli.
    monkeypatch.setattr(cli, "make_llm_client", lambda provider, model=None: fake_client)


def write_inputs(tmp_path):
    prd_path = tmp_path / "prd.md"
    prd_path.write_text(PRD_TEXT, encoding="utf-8")
    diff_path = tmp_path / "change.diff"
    diff_path.write_text(DIFF_TEXT, encoding="utf-8")
    return prd_path, diff_path


def test_check_with_diff_file_prints_statuses_and_exits_0(tmp_path, monkeypatch, capsys):
    prd_path, diff_path = write_inputs(tmp_path)
    use_fake_client(monkeypatch, ScriptedLLMClient([EXTRACTION_ANSWER, CHECK_ANSWER]))

    exit_code = cli.main(["check", str(prd_path), "--diff", str(diff_path)])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "requirements: new" in output
    assert "REQ-001 | DONE | The rate is 10% from 100. | rate = 0.10" in output
    assert "Undocumented behaviour:\n  none" in output
    # The fake is a free provider ("ollama") without token counts.
    assert "0 in / 0 out tokens" in output
    assert "cost n/a (free provider)" in output


def test_check_prints_each_undocumented_behaviour(tmp_path, monkeypatch, capsys):
    prd_path, diff_path = write_inputs(tmp_path)
    check_answer = json.loads(CHECK_ANSWER)
    check_answer["undocumented_behaviour"] = [
        "Staff accounts get the discount too.",
        "Orders over 1000 get free delivery.",
    ]
    use_fake_client(monkeypatch, ScriptedLLMClient([EXTRACTION_ANSWER, json.dumps(check_answer)]))

    exit_code = cli.main(["check", str(prd_path), "--diff", str(diff_path)])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert (
        "Undocumented behaviour:\n"
        "  - Staff accounts get the discount too.\n"
        "  - Orders over 1000 get free delivery.\n"
    ) in output
    assert "  none" not in output


def make_extraction_answer(*quotes):
    """Return an extraction answer with one requirement per quote."""
    requirements = [
        {"text": f"Rule: {quote}", "quote": quote, "category": "functional"} for quote in quotes
    ]
    return json.dumps({"requirements": requirements})


def test_check_leaves_out_a_requirement_with_an_invented_quote(tmp_path, monkeypatch, capsys):
    prd_path, diff_path = write_inputs(tmp_path)
    extraction_answer = make_extraction_answer(
        "Orders of 100 or more get a 10% discount.", "Refunds are paid\nwithin 3 days."
    )
    fake_client = ScriptedLLMClient([extraction_answer, CHECK_ANSWER])
    use_fake_client(monkeypatch, fake_client)

    exit_code = cli.main(["check", str(prd_path), "--diff", str(diff_path)])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert (
        'not checked: REQ-002, its quote is not in the PRD: "Refunds are paid within 3 days."\n'
    ) in output
    assert "REQ-001 | DONE" in output
    # Without the filter the gate would add a status line for it: "no status from the model".
    assert "REQ-002 | " not in output
    assert "Refunds" not in fake_client.prompts[-1]


def test_check_with_only_invented_quotes_exits_1_and_pays_for_no_check(
    tmp_path, monkeypatch, capsys
):
    prd_path, diff_path = write_inputs(tmp_path)
    # Only the extraction answer: a check call would find no answer left.
    fake_client = ScriptedLLMClient([make_extraction_answer("Refunds are paid within 3 days.")])
    use_fake_client(monkeypatch, fake_client)

    exit_code = cli.main(["check", str(prd_path), "--diff", str(diff_path)])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "nothing to check: no requirement of prd.md has its quote in the PRD" in captured.err
    assert captured.out == ""
    assert fake_client.call_count == 1


def test_help_names_the_real_default_provider(capsys):
    with pytest.raises(SystemExit):
        cli.main(["check", "--help"])

    # argparse breaks long lines, so the text is compared without its line ends.
    help_text = " ".join(capsys.readouterr().out.split())
    assert f"PRDRIFT_LLM_PROVIDER or {config.DEFAULT_LLM_PROVIDER})" in help_text


def test_repo_without_head_is_a_usage_error(tmp_path, capsys):
    prd_path, _ = write_inputs(tmp_path)

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["check", str(prd_path), "--repo", str(tmp_path), "--base", "main"])

    assert exit_info.value.code == 2
    assert "--repo needs both --base and --head" in capsys.readouterr().err


def test_llm_response_error_exits_1_with_one_line_on_stderr(tmp_path, monkeypatch, capsys):
    prd_path, diff_path = write_inputs(tmp_path)
    error = LLMResponseError("answer cut at the token limit")
    use_fake_client(monkeypatch, FakeLLMClient("", error=error))

    exit_code = cli.main(["check", str(prd_path), "--diff", str(diff_path)])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "error: LLMResponseError: answer cut at the token limit" in captured.err
    assert captured.out == ""


def test_second_check_reuses_the_requirements(tmp_path, monkeypatch, capsys):
    prd_path, diff_path = write_inputs(tmp_path)
    use_fake_client(monkeypatch, ScriptedLLMClient([EXTRACTION_ANSWER, CHECK_ANSWER]))
    cli.main(["check", str(prd_path), "--diff", str(diff_path)])
    capsys.readouterr()

    # Only the check answer: the stored requirements need no new extraction call.
    use_fake_client(monkeypatch, ScriptedLLMClient([CHECK_ANSWER]))
    exit_code = cli.main(["check", str(prd_path), "--diff", str(diff_path)])

    assert exit_code == 0
    assert "requirements: reused" in capsys.readouterr().out


def test_check_with_repo_reads_the_diff_from_git(tmp_path, monkeypatch, capsys):
    prd_path, _ = write_inputs(tmp_path)
    use_fake_client(monkeypatch, ScriptedLLMClient([EXTRACTION_ANSWER, CHECK_ANSWER]))
    git_calls = []

    def fake_get_code_change(repo_path, base_ref, head_ref):
        git_calls.append((repo_path, base_ref, head_ref))
        return CodeChange(
            base_ref=base_ref,
            head_ref=head_ref,
            head_sha="b" * 40,
            changed_files=("shop/discount.py",),
            diff=DIFF_TEXT,
        )

    monkeypatch.setattr(cli, "get_code_change", fake_get_code_change)
    arguments = ["check", str(prd_path), "--repo", str(tmp_path), "--base", "main"]

    exit_code = cli.main([*arguments, "--head", "feature"])

    assert exit_code == 0
    assert git_calls == [(tmp_path, "main", "feature")]
    assert "REQ-001 | DONE" in capsys.readouterr().out


def test_diff_file_in_another_encoding_is_still_read(tmp_path, monkeypatch, capsys):
    prd_path, diff_path = write_inputs(tmp_path)
    # Byte 0xE9 is "e" with an accent in cp1252, and it is not valid UTF-8.
    diff_path.write_bytes(DIFF_TEXT.encode("utf-8") + b"+# caf\xe9\n")
    use_fake_client(monkeypatch, ScriptedLLMClient([EXTRACTION_ANSWER, CHECK_ANSWER]))

    exit_code = cli.main(["check", str(prd_path), "--diff", str(diff_path)])

    assert exit_code == 0
    assert "REQ-001 | DONE" in capsys.readouterr().out


def test_answer_that_breaks_the_schema_exits_1(tmp_path, monkeypatch, capsys):
    prd_path, diff_path = write_inputs(tmp_path)
    broken_answer = '{"statuses": "all done", "undocumented_behaviour": []}'
    use_fake_client(monkeypatch, ScriptedLLMClient([EXTRACTION_ANSWER, broken_answer]))

    exit_code = cli.main(["check", str(prd_path), "--diff", str(diff_path)])

    assert exit_code == 1
    assert "error: the model's answer does not match CheckResult" in capsys.readouterr().err


def test_broken_docx_exits_1_with_one_line_on_stderr(tmp_path, monkeypatch, capsys):
    prd_path = tmp_path / "prd.docx"
    prd_path.write_bytes(b"not a zip archive")
    use_fake_client(monkeypatch, ScriptedLLMClient([EXTRACTION_ANSWER]))

    exit_code = cli.main(["ingest", str(prd_path)])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "error: ValueError: prd.docx is not a valid .docx file" in captured.err
    assert captured.out == ""


def test_lost_ledger_line_does_not_fail_the_check(tmp_path, monkeypatch, capsys):
    prd_path, diff_path = write_inputs(tmp_path)
    use_fake_client(monkeypatch, ScriptedLLMClient([EXTRACTION_ANSWER, CHECK_ANSWER]))
    write_ledger_line = accounting.append_ledger_entry

    def fail_for_the_check_call(entry, ledger_path=None):
        if entry.prompt_name == "check_pr":
            raise OSError("disk full")
        write_ledger_line(entry, ledger_path)

    monkeypatch.setattr(accounting, "append_ledger_entry", fail_for_the_check_call)

    exit_code = cli.main(["check", str(prd_path), "--diff", str(diff_path)])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "REQ-001 | DONE" in output
    # The summary comes from the run's entries in memory, so the lost line changes nothing.
    assert "cost n/a (free provider)" in output.splitlines()[-1]
    assert "cost unknown" not in output


def test_a_paid_check_with_a_lost_ledger_line_prints_its_full_cost(tmp_path, monkeypatch, capsys):
    prd_path, diff_path = write_inputs(tmp_path)
    paid_client = ScriptedLLMClient(
        [EXTRACTION_ANSWER, CHECK_ANSWER],
        provider="anthropic",
        model="claude-opus-5-5",
        input_tokens=1000,
        output_tokens=100,
    )
    use_fake_client(monkeypatch, paid_client)

    def fail_to_write(entry, ledger_path=None):
        raise OSError("disk full")

    monkeypatch.setattr(accounting, "append_ledger_entry", fail_to_write)

    exit_code = cli.main(["check", str(prd_path), "--diff", str(diff_path)])

    # The run is the check call only: the extraction's cost stays outside it.
    check_cost = compute_cost_usd("anthropic", "claude-opus-5-5", 1000, 100)
    summary = capsys.readouterr().out.splitlines()[-1]
    assert exit_code == 0
    assert "1000 in / 100 out tokens" in summary
    assert f"cost ${check_cost:.4f}" in summary


def test_ingest_prints_requirements_and_what_was_reused(tmp_path, monkeypatch, capsys):
    prd_path, _ = write_inputs(tmp_path)
    use_fake_client(monkeypatch, ScriptedLLMClient([EXTRACTION_ANSWER]))

    exit_code = cli.main(["ingest", str(prd_path)])

    lines = capsys.readouterr().out.splitlines()
    assert exit_code == 0
    assert lines[0].startswith("REQ-001 | functional | - | ")
    assert lines[0].endswith(" | Orders of 100 or more get 10% off.")
    assert lines[1] == "snapshot: new | requirements: new | ungrounded: none"
    assert cli.UNGROUNDED_NOTE not in lines


def test_ingest_says_what_happens_to_a_requirement_with_an_invented_quote(
    tmp_path, monkeypatch, capsys
):
    prd_path, _ = write_inputs(tmp_path)
    extraction_answer = make_extraction_answer(
        "Orders of 100 or more get a 10% discount.", "Refunds are paid within 3 days."
    )
    use_fake_client(monkeypatch, ScriptedLLMClient([extraction_answer]))

    assert cli.main(["ingest", str(prd_path)]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[2:] == [
        "snapshot: new | requirements: new | ungrounded: REQ-002",
        cli.UNGROUNDED_NOTE,
    ]


def record_document_names(monkeypatch):
    """Replace ingest_document in cli and return the list of document names it was called with."""
    document_names = []

    def fake_ingest_document(path, llm_client, **options):
        document_names.append(options["document"].name)
        raise ValueError("stop after the document name")

    monkeypatch.setattr(cli, "ingest_document", fake_ingest_document)
    # No store is used: the fake stops before it, and a Postgres store would need a database.
    monkeypatch.setattr(cli, "make_snapshot_store", lambda storage, data_dir: None)
    monkeypatch.setattr(cli, "make_ledger", lambda storage, data_dir: None)
    monkeypatch.setattr(cli, "make_pull_request_lock", lambda storage: None)
    return document_names


def test_ingest_without_a_name_stores_the_document_under_its_file_name(tmp_path, monkeypatch):
    prd_path, _ = write_inputs(tmp_path)
    use_fake_client(monkeypatch, ScriptedLLMClient([EXTRACTION_ANSWER]))
    document_names = record_document_names(monkeypatch)

    cli.main(["ingest", str(prd_path)])

    assert document_names == ["prd.md"]


def test_ingest_with_a_name_stores_the_document_under_it(tmp_path, monkeypatch):
    prd_path, _ = write_inputs(tmp_path)
    use_fake_client(monkeypatch, ScriptedLLMClient([EXTRACTION_ANSWER]))
    monkeypatch.setattr(config, "STORAGE", "postgres")
    document_names = record_document_names(monkeypatch)

    cli.main(["ingest", str(prd_path), "--name", "pricing"])

    assert document_names == ["pricing"]


def test_name_with_file_storage_is_a_usage_error(tmp_path, capsys):
    prd_path, _ = write_inputs(tmp_path)

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["ingest", str(prd_path), "--name", "pricing"])

    assert exit_info.value.code == 2
    assert "--name needs PRDRIFT_STORAGE=postgres" in capsys.readouterr().err


def test_bad_name_is_a_usage_error(tmp_path, monkeypatch, capsys):
    prd_path, _ = write_inputs(tmp_path)
    monkeypatch.setattr(config, "STORAGE", "postgres")

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["ingest", str(prd_path), "--name", " pricing"])

    assert exit_info.value.code == 2
    assert "--name must not start or end with a space" in capsys.readouterr().err


def test_name_of_a_jira_card_cannot_be_taken_by_a_file(tmp_path, monkeypatch, capsys):
    prd_path, _ = write_inputs(tmp_path)
    monkeypatch.setattr(config, "STORAGE", "postgres")

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["ingest", str(prd_path), "--name", "jira:DRIFT-41"])

    assert exit_info.value.code == 2
    assert "--name must not start with 'jira:', which names Jira cards" in capsys.readouterr().err


def make_ledger_entry(provider, model, input_tokens, cost_usd, duration_ms, is_ok=True):
    return LedgerEntry(
        timestamp="2026-10-19T10:00:00+00:00",
        run_id="run-1",
        tenant_id="local",
        provider=provider,
        model=model,
        model_version=None,
        prompt_name="check_pr",
        prompt_version="v1",
        input_hash="hash",
        input_tokens=input_tokens,
        output_tokens=100,
        cache_read_input_tokens=None,
        cache_write_input_tokens=None,
        duration_ms=duration_ms,
        cost_usd=cost_usd,
        stop_reason="stop",
        ok=is_ok,
        error_type=None if is_ok else "ValidationError",
    )


def test_ledger_prints_totals_per_provider_and_model(data_dir, capsys):
    ledger_path = data_dir / LEDGER_FILE_NAME
    entries = [
        make_ledger_entry("anthropic", "claude-opus-5-5", 800, 0.01, 2000),
        make_ledger_entry("anthropic", "claude-opus-5-5", 900, 0.02, 4000),
        make_ledger_entry("anthropic", "claude-opus-5-5", 700, 0.005, 9000, is_ok=False),
        make_ledger_entry("groq", "openai/gpt-oss-20b", 850, None, 1000),
    ]
    for entry in entries:
        append_ledger_entry(entry, ledger_path)

    exit_code = cli.main(["ledger"])

    lines = capsys.readouterr().out.splitlines()
    assert exit_code == 0
    assert lines == [
        (
            "anthropic | claude-opus-5-5 | 3 calls, 1 failed | 2400 in / 300 out tokens"
            " | cost $0.0350 | median 4.0 s"
        ),
        (
            "groq | openai/gpt-oss-20b | 1 calls, 0 failed | 850 in / 100 out tokens"
            " | cost n/a (free provider) | median 1.0 s"
        ),
    ]


def test_timeout_exits_1_with_try_later_hint_and_the_failed_call_in_the_ledger(
    tmp_path, monkeypatch, capsys
):
    prd_path, diff_path = write_inputs(tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    error = LLMTimeoutError("ollama", "gemma4:cloud", waited_seconds=120.2)
    use_fake_client(monkeypatch, FakeLLMClient("", error=error))

    exit_code = cli.main(["check", str(prd_path), "--diff", str(diff_path)])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == (
        "error: ollama/gemma4:cloud did not answer in 120 s; the provider may be overloaded, "
        "try again later or use --provider: anthropic (claude-opus-5-6)\n"
    )
    assert captured.out == ""
    # The extraction call timed out; accounting still wrote it, as a failed call.
    ledger_lines = (config.DATA_DIR / LEDGER_FILE_NAME).read_text(encoding="utf-8").splitlines()
    entry = json.loads(ledger_lines[-1])
    assert entry["ok"] is False
    assert entry["error_type"] == "LLMTimeoutError"


def test_timeout_hint_skips_providers_without_a_key_and_the_same_model(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    error = LLMTimeoutError("ollama-openai", "gemma4:cloud", waited_seconds=61)

    # ollama runs the same gemma4:cloud; anthropic has no key.
    assert cli.list_alternatives(error) == ["groq (openai/gpt-oss-20b)"]


def test_timeout_hint_without_alternatives_says_only_try_again_later(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    error = LLMTimeoutError("ollama", "gemma4:cloud", waited_seconds=61)

    assert cli.describe_timeout(error) == (
        "ollama/gemma4:cloud did not answer in 61 s; the provider may be overloaded, "
        "try again later"
    )


def test_config_prints_the_defaults_when_there_is_no_file(tmp_path, capsys):
    exit_code = cli.main(["config", "--file", str(tmp_path / ".prdrift.yml")])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "budget_usd_per_pr: 0.05" in output
    assert "- security" in output


def test_config_with_a_broken_file_exits_1_with_one_line_per_problem(tmp_path, capsys):
    config_path = tmp_path / ".prdrift.yml"
    config_path.write_text("ignore_paths: [docs/**]\nbudget_usd_per_pr: 0\n", encoding="utf-8")

    exit_code = cli.main(["config", "--file", str(config_path)])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    assert captured.err.startswith("error: .prdrift.yml is not a valid PRDrift config:\n")
    assert "  budget_usd_per_pr: " in captured.err
    assert "  ignore_paths: Extra inputs are not permitted" in captured.err


def test_config_prints_only_the_source_a_document_uses(tmp_path, capsys):
    config_path = tmp_path / ".prdrift.yml"
    config_path.write_text("documents:\n  - document: pricing\n    paths: [src/**]\n")

    cli.main(["config", "--file", str(config_path)])

    output = capsys.readouterr().out
    assert "- document: pricing\n" in output
    assert "prd:" not in output


def test_config_prints_a_hebrew_path_as_it_is(tmp_path, capsys):
    config_path = tmp_path / ".prdrift.yml"
    # A Hebrew file name, written as escapes so the test source stays ASCII.
    hebrew_path = "docs/\u05de\u05e1\u05de\u05da.md"
    config_path.write_text(
        f"documents:\n  - prd: {hebrew_path}\n    paths: [src/**]\n", encoding="utf-8"
    )

    exit_code = cli.main(["config", "--file", str(config_path)])

    assert exit_code == 0
    assert f"- prd: {hebrew_path}" in capsys.readouterr().out


class UnreachableDatabaseStore(UnusedSnapshotStore):
    """A snapshot store whose first query fails the way SQLAlchemy reports a database error."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    def find_snapshot_by_source_hash(self, tenant_id: str, source_hash: str) -> Snapshot | None:
        raise self.error


def use_failing_store(monkeypatch, error):
    # cli.py did "from ... import make_snapshot_store", so the name to replace lives in cli.
    monkeypatch.setattr(
        cli, "make_snapshot_store", lambda storage, data_dir: UnreachableDatabaseStore(error)
    )


def test_database_without_tables_exits_1_with_the_migration_hint(tmp_path, monkeypatch, capsys):
    prd_path = tmp_path / "prd.md"
    prd_path.write_text(PRD_TEXT, encoding="utf-8")
    fake_client = FakeLLMClient(EXTRACTION_ANSWER)
    use_fake_client(monkeypatch, fake_client)
    missing_table = Exception('relation "snapshots" does not exist\nLINE 2: FROM snapshots')
    use_failing_store(monkeypatch, ProgrammingError("SELECT ...", {}, missing_table))

    exit_code = cli.main(["ingest", str(prd_path)])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == (
        'error: database error: relation "snapshots" does not exist; if the tables are missing, '
        "run 'uv run --env-file .env alembic upgrade head'\n"
    )
    assert fake_client.call_count == 0


def test_unreachable_database_exits_1_with_one_line(tmp_path, monkeypatch, capsys):
    prd_path = tmp_path / "prd.md"
    prd_path.write_text(PRD_TEXT, encoding="utf-8")
    use_fake_client(monkeypatch, FakeLLMClient(EXTRACTION_ANSWER))
    refused = Exception("connection refused")
    use_failing_store(monkeypatch, OperationalError("SELECT ...", {}, refused))

    exit_code = cli.main(["ingest", str(prd_path)])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err.startswith("error: cannot reach the database in PRDRIFT_DATABASE_URL")
    assert len(captured.err.splitlines()) == 1


def test_a_document_lock_held_too_long_exits_1_with_one_line(tmp_path, monkeypatch, capsys):
    prd_path = tmp_path / "prd.md"
    prd_path.write_text(PRD_TEXT, encoding="utf-8")
    fake_client = FakeLLMClient(EXTRACTION_ANSWER)
    use_fake_client(monkeypatch, fake_client)
    ingest_lock = InProcessPullRequestLock(wait_seconds=0.05)
    monkeypatch.setattr(cli, "make_pull_request_lock", lambda storage: ingest_lock)
    held_key = DocumentLockKey(tenant_id=LOCAL_TENANT_ID, document=DocumentKey(name="prd.md"))

    # Another run holds the document: the command waits 0.05 s and gives up.
    with ingest_lock.hold(held_key):
        exit_code = cli.main(["ingest", str(prd_path)])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err.startswith("error: waited 0 s for an earlier run of document prd.md;")
    assert len(captured.err.splitlines()) == 1
    assert fake_client.call_count == 0


def test_ledger_does_not_call_a_paid_ollama_cloud_model_free(data_dir, capsys):
    # A cost of None on an Ollama cloud model means "not known", not "free": it is paid per token.
    append_ledger_entry(
        make_ledger_entry("ollama", "gemma4:cloud", 900, None, 1500), data_dir / LEDGER_FILE_NAME
    )

    cli.main(["ledger"])

    [line] = capsys.readouterr().out.splitlines()
    assert "cost unknown" in line
    assert "free provider" not in line


# prdrift approve (PRD F-04, ADR-0018)

PRD_MARKDOWN = (
    "# Pricing\n\nOrders get 10% off.\n\nGift cards get no discount.\n\n"
    "The checkout should feel fast.\n"
)
KEEP = make_requirement("REQ-001", text="Orders get 10% off.", quote="Orders get 10% off.")
GIFT_CARDS = make_requirement(
    "REQ-002", text="Gift cards get no discount.", quote="Gift cards get no discount."
)
FAST = make_requirement(
    "REQ-003", text="The checkout should feel fast.", quote="The checkout should feel fast."
)
INVENTED = make_requirement(
    "REQ-004", text="Refunds take 3 days.", quote="Refunds are paid within 3 days."
)


class DecisionOnlyStore(UnusedSnapshotStore):
    """The two store methods prdrift approve uses, with one registered document."""

    def __init__(self, review_state: DocumentReviewState) -> None:
        self.review_state = review_state
        self.saved: list[tuple[int, str, Decision, str, DecisionSource]] = []
        self.saved_reasons: list[str | None] = []

    def load_document_review(
        self, tenant_id: str, document: DocumentKey
    ) -> DocumentReviewState | None:
        if document.name == "pricing":
            return self.review_state
        return None

    def save_requirement_decisions(
        self,
        tenant_id: str,
        set_id: int,
        decisions: list[RequirementDecision],
        decided_by: str,
        source: DecisionSource,
    ) -> None:
        self.saved.extend(
            (set_id, decision.requirement.req_id, decision.decision, decided_by, source)
            for decision in decisions
        )
        self.saved_reasons.extend(decision.reason for decision in decisions)


def make_review_state(requirements, accepted=()):
    snapshot = Snapshot(
        source_kind="markdown",
        source_name="pricing.md",
        source_hash="a" * 64,
        content_hash="b" * 64,
        markdown=PRD_MARKDOWN,
        anchors=(),
        comments=(),
    )
    newest = StoredRequirementSet(
        set_id=7, version_number=2, snapshot=snapshot, requirements=list(requirements)
    )
    decisions = [
        RequirementDecision(requirement=requirement, decision="accepted")
        for requirement in accepted
    ]
    return DocumentReviewState(newest=newest, decisions=decisions)


def use_decision_store(monkeypatch, review_state, answers):
    store = DecisionOnlyStore(review_state)
    monkeypatch.setattr(config, "STORAGE", "postgres")
    monkeypatch.setattr(cli, "make_snapshot_store", lambda storage, data_dir: store)
    monkeypatch.setattr(cli.getpass, "getuser", lambda: "pm-bob")
    remaining_answers = iter(answers)

    def answer(question):
        try:
            return next(remaining_answers)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr("builtins.input", answer)
    return store


def test_approve_asks_only_about_waiting_requirements(monkeypatch, capsys):
    store = use_decision_store(
        monkeypatch,
        make_review_state([KEEP, GIFT_CARDS, FAST], accepted=[KEEP]),
        ["a", "r", "a goal, not a rule"],
    )

    assert cli.main(["approve", "pricing"]) == 0

    output = capsys.readouterr().out
    assert (
        "pricing version 2: 1 checked, 2 waiting, 0 not a requirement, 0 read anew, 0 lost, "
        "0 without a quote in the PRD"
    ) in output
    assert "[1/2]" in output
    assert "new       REQ-002 | functional | - | Gift cards get no discount." in output
    # Accepted and unchanged: not shown without --all.
    assert "Orders get 10% off." not in output
    assert store.saved == [
        (7, "REQ-002", "accepted", "pm-bob", "cli"),
        (7, "REQ-003", "not_a_requirement", "pm-bob", "cli"),
    ]
    assert "saved: 1 accepted, 1 not a requirement, 0 still waiting" in output
    # A PRD written by people carries no AI-extracted note.
    assert "AI-extracted" not in output


def test_approve_of_a_jira_card_says_its_requirements_are_ai_extracted(monkeypatch, capsys):
    review_state = make_review_state([GIFT_CARDS])
    card_snapshot = review_state.newest.snapshot.model_copy(
        update={"source_kind": "jira", "source_name": "DRIFT-41"}
    )
    newest = review_state.newest.model_copy(update={"snapshot": card_snapshot})
    use_decision_store(monkeypatch, review_state.model_copy(update={"newest": newest}), ["s"])

    assert cli.main(["approve", "pricing"]) == 0

    assert cli.JIRA_SOURCE_NOTE.format(key="DRIFT-41") in capsys.readouterr().out


def test_all_lists_the_accepted_requirements_too(monkeypatch, capsys):
    use_decision_store(monkeypatch, make_review_state([KEEP, GIFT_CARDS], accepted=[KEEP]), ["s"])

    cli.main(["approve", "pricing", "--all"])

    assert "accepted  REQ-001 | functional | - | Orders get 10% off." in capsys.readouterr().out


def test_accept_all_remaining_decides_the_rest_without_more_questions(monkeypatch, capsys):
    store = use_decision_store(monkeypatch, make_review_state([KEEP, GIFT_CARDS, FAST]), ["s", "A"])

    cli.main(["approve", "pricing"])

    assert [item[1:3] for item in store.saved] == [
        ("REQ-002", "accepted"),
        ("REQ-003", "accepted"),
    ]


def test_quit_saves_what_was_decided_before_it(monkeypatch, capsys):
    store = use_decision_store(monkeypatch, make_review_state([KEEP, GIFT_CARDS]), ["a", "q"])

    cli.main(["approve", "pricing"])

    assert [item[1] for item in store.saved] == ["REQ-001"]
    assert "1 still waiting" in capsys.readouterr().out


def test_without_a_console_nothing_is_decided(monkeypatch, capsys):
    store = use_decision_store(monkeypatch, make_review_state([KEEP, GIFT_CARDS]), [])

    assert cli.main(["approve", "pricing"]) == 0

    assert store.saved == []
    assert "nothing decided" in capsys.readouterr().out


def test_an_answer_that_is_not_understood_skips_the_requirement(monkeypatch, capsys):
    store = use_decision_store(monkeypatch, make_review_state([KEEP]), ["yes please"])

    cli.main(["approve", "pricing"])

    assert store.saved == []
    assert "not understood: skipped" in capsys.readouterr().out


def test_a_new_reading_is_told_and_not_asked(monkeypatch, capsys):
    # PM review of DRIFT-15: the PRD sentence did not change, so the accepted reading stays.
    new_reading = KEEP.model_copy(update={"text": "Every order gets 10% off."})
    store = use_decision_store(monkeypatch, make_review_state([new_reading], accepted=[KEEP]), [])

    cli.main(["approve", "pricing"])

    output = capsys.readouterr().out
    assert "read anew REQ-001 | functional | - | Every order gets 10% off." in output
    assert "still checked as accepted: Orders get 10% off." in output
    assert "nothing waits for a decision" in output
    assert store.saved == []


def test_a_reason_for_not_a_requirement_is_saved(monkeypatch, capsys):
    store = use_decision_store(monkeypatch, make_review_state([FAST]), ["r", "a goal"])

    cli.main(["approve", "pricing"])

    assert store.saved_reasons == ["a goal"]


def test_an_empty_reason_is_none(monkeypatch, capsys):
    store = use_decision_store(monkeypatch, make_review_state([FAST]), ["r", ""])

    cli.main(["approve", "pricing"])

    assert store.saved_reasons == [None]


def test_a_lost_requirement_is_reported_and_not_asked(monkeypatch, capsys):
    # Accepted earlier, dropped by the new extraction, but the PRD still has its sentence.
    store = use_decision_store(
        monkeypatch, make_review_state([KEEP], accepted=[KEEP, GIFT_CARDS]), []
    )

    cli.main(["approve", "pricing"])

    output = capsys.readouterr().out
    assert "lost      REQ-002" in output
    assert "nothing waits for a decision" in output
    assert store.saved == []


def test_a_requirement_with_an_invented_quote_is_told_and_not_asked(monkeypatch, capsys):
    store = use_decision_store(monkeypatch, make_review_state([KEEP, INVENTED]), ["A"])

    assert cli.main(["approve", "pricing"]) == 0

    output = capsys.readouterr().out
    assert "1 waiting" in output
    assert "1 without a quote in the PRD" in output
    assert "no quote  REQ-004 | functional | - | Refunds take 3 days." in output
    assert (
        "not checked, cannot be accepted; its quote is not in the PRD: "
        '"Refunds are paid within 3 days."'
    ) in output
    # "accept all remaining" accepts only what was asked.
    assert [item[1] for item in store.saved] == ["REQ-001"]


def test_approve_by_id_refuses_an_invented_quote_in_one_line(monkeypatch, capsys):
    store = use_decision_store(monkeypatch, make_review_state([KEEP, INVENTED]), [])

    assert cli.main(["approve", "pricing", "REQ-001", "REQ-004"]) == 1

    error_lines = capsys.readouterr().err.splitlines()
    assert len(error_lines) == 1
    assert "pricing: cannot accept REQ-004: the quote is not in the PRD" in error_lines[0]
    assert store.saved == []


def test_an_invented_quote_can_be_rejected_by_id(monkeypatch, capsys):
    store = use_decision_store(monkeypatch, make_review_state([KEEP, INVENTED]), [])

    assert cli.main(["reject", "pricing", "REQ-004"]) == 0

    assert [item[1:3] for item in store.saved] == [("REQ-004", "not_a_requirement")]


def test_approve_of_an_unknown_name_is_an_error(monkeypatch, capsys):
    use_decision_store(monkeypatch, make_review_state([KEEP]), [])

    assert cli.main(["approve", "checkout"]) == 1

    assert "no document is registered under the name 'checkout'" in capsys.readouterr().err


def test_approve_with_file_storage_is_a_usage_error(monkeypatch, capsys):
    monkeypatch.setattr(config, "STORAGE", "files")

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["approve", "pricing"])

    assert exit_info.value.code == 2
    assert "approve needs PRDRIFT_STORAGE=postgres" in capsys.readouterr().err


# Decisions by id, with no questions.


def test_reject_by_id_saves_the_reason_and_says_what_changed(monkeypatch, capsys):
    store = use_decision_store(
        monkeypatch, make_review_state([KEEP, FAST], accepted=[KEEP, FAST]), []
    )

    exit_code = cli.main(["reject", "pricing", "req-003", "--reason", "a goal, not a rule"])

    assert exit_code == 0
    assert store.saved == [(7, "REQ-003", "not_a_requirement", "pm-bob", "cli")]
    assert store.saved_reasons == ["a goal, not a rule"]
    output = capsys.readouterr().out
    assert "Marked REQ-003 of pricing version 2 as not a requirement (a goal, not a rule)" in output


def test_approve_by_id_accepts_with_no_questions(monkeypatch, capsys):
    store = use_decision_store(monkeypatch, make_review_state([KEEP, GIFT_CARDS]), [])

    assert cli.main(["approve", "pricing", "REQ-002"]) == 0

    assert [item[1:3] for item in store.saved] == [("REQ-002", "accepted")]
    assert "Accepted REQ-002 of pricing version 2: it is checked from now on." in (
        capsys.readouterr().out
    )


def test_approve_by_id_of_an_accepted_one_says_so(monkeypatch, capsys):
    store = use_decision_store(monkeypatch, make_review_state([KEEP], accepted=[KEEP]), [])

    cli.main(["approve", "pricing", "REQ-001"])

    assert store.saved == []
    assert "REQ-001 accepted already." in capsys.readouterr().out


def test_an_unknown_id_is_one_line_and_exit_code_1(monkeypatch, capsys):
    use_decision_store(monkeypatch, make_review_state([KEEP]), [])

    assert cli.main(["reject", "pricing", "REQ-099"]) == 1

    assert "error: pricing: the newest version has no REQ-099" in capsys.readouterr().err


def test_reject_without_ids_is_a_usage_error(monkeypatch, capsys):
    monkeypatch.setattr(config, "STORAGE", "postgres")

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["reject", "pricing"])

    assert exit_info.value.code == 2


def test_reject_with_file_storage_is_a_usage_error(monkeypatch, capsys):
    monkeypatch.setattr(config, "STORAGE", "files")

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["reject", "pricing", "REQ-001"])

    assert exit_info.value.code == 2
    assert "reject needs PRDRIFT_STORAGE=postgres" in capsys.readouterr().err


def test_import_ledger_with_file_storage_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["import-ledger"])

    assert exit_info.value.code == 2
    assert "import-ledger needs PRDRIFT_STORAGE=postgres" in capsys.readouterr().err


def test_import_ledger_without_a_ledger_file_imports_nothing(monkeypatch, capsys):
    # The file is checked first, so no database is reached.
    monkeypatch.setattr(config, "STORAGE", "postgres")

    exit_code = cli.main(["import-ledger"])

    assert exit_code == 0
    assert "nothing to import" in capsys.readouterr().out


def test_ledger_reads_the_storage_that_prdrift_storage_names(monkeypatch, capsys):
    class EmptyTableLedger:
        def sum_by_model(self, tenant_id):
            return {}

    monkeypatch.setattr(config, "STORAGE", "postgres")
    monkeypatch.setattr(cli, "make_ledger", lambda storage, data_dir: EmptyTableLedger())

    cli.main(["ledger"])

    assert capsys.readouterr().out == "ledger is empty\n"


JIRA_CARD = {
    "key": "DRIFT-41",
    "fields": {
        "summary": "Discounts",
        "description": {
            "type": "doc",
            "version": 1,
            "content": [
                {
                    "type": "heading",
                    "attrs": {"level": 2},
                    "content": [{"type": "text", "text": "Done when"}],
                },
                {
                    "type": "paragraph",
                    "content": [
                        {"type": "text", "text": "Orders of 100 or more get a 10% discount."}
                    ],
                },
                {
                    "type": "heading",
                    "attrs": {"level": 2},
                    "content": [{"type": "text", "text": "Implementation notes"}],
                },
                {"type": "paragraph", "content": [{"type": "text", "text": "Not a rule."}]},
            ],
        },
    },
}
JIRA_TOKEN = "jira-token-secret"


def use_fake_jira(monkeypatch, handler):
    """Point the CLI at a fake Jira site; the real Jira is never called."""
    monkeypatch.setattr(config, "JIRA_BASE_URL", "https://example.atlassian.net")
    monkeypatch.setattr(config, "JIRA_EMAIL", "owner@example.com")
    monkeypatch.setattr(config, "JIRA_API_TOKEN", JIRA_TOKEN)
    real_client = jira.JiraClient

    def make_fake_jira_client(base_url, email, api_token):
        return real_client(base_url, email, api_token, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(jira, "JiraClient", make_fake_jira_client)


def answer_jira_with(status_code, body):
    def handler(request):
        return httpx.Response(status_code, json=body)

    return handler


def record_ingested_snapshots(monkeypatch):
    """Replace ingest_snapshot in cli and return what it was called with."""
    calls = []

    def fake_ingest_snapshot(snapshot, llm_client, **options):
        calls.append((snapshot, options["document"].name))
        raise ValueError("stop after the snapshot")

    monkeypatch.setattr(cli, "ingest_snapshot", fake_ingest_snapshot)
    monkeypatch.setattr(cli, "make_snapshot_store", lambda storage, data_dir: None)
    monkeypatch.setattr(cli, "make_ledger", lambda storage, data_dir: None)
    monkeypatch.setattr(cli, "make_pull_request_lock", lambda storage: None)
    return calls


def test_ingest_jira_registers_only_the_done_when_section(monkeypatch):
    monkeypatch.setattr(config, "STORAGE", "postgres")
    use_fake_client(monkeypatch, ScriptedLLMClient([EXTRACTION_ANSWER]))
    use_fake_jira(monkeypatch, answer_jira_with(200, JIRA_CARD))
    calls = record_ingested_snapshots(monkeypatch)

    # A lower-case key is the same card.
    cli.main(["ingest", "--jira", "drift-41"])

    snapshot, document_name = calls[0]
    assert document_name == "jira:DRIFT-41"
    assert snapshot.source_kind == "jira"
    assert snapshot.markdown == "## Done when\n\nOrders of 100 or more get a 10% discount.\n"


def test_ingest_jira_prints_requirements_and_the_ai_extracted_note(monkeypatch, capsys):
    # The file store stands in for Postgres: the flow is the same, and no database is needed.
    monkeypatch.setattr(config, "STORAGE", "postgres")
    monkeypatch.setattr(
        cli, "make_snapshot_store", lambda storage, data_dir: LocalFileStore(data_dir)
    )
    monkeypatch.setattr(
        cli, "make_ledger", lambda storage, data_dir: JsonLinesLedger(data_dir / LEDGER_FILE_NAME)
    )
    monkeypatch.setattr(cli, "make_pull_request_lock", lambda storage: InProcessPullRequestLock())
    use_fake_client(monkeypatch, ScriptedLLMClient([EXTRACTION_ANSWER]))
    use_fake_jira(monkeypatch, answer_jira_with(200, JIRA_CARD))

    exit_code = cli.main(["ingest", "--jira", "DRIFT-41"])

    lines = capsys.readouterr().out.splitlines()
    assert exit_code == 0
    assert lines[0].endswith(" | Orders of 100 or more get 10% off.")
    assert lines[1] == "snapshot: new | requirements: new | ungrounded: none"
    assert lines[2] == (
        "source: Jira card DRIFT-41, 'Done when' section; requirements AI-extracted from task "
        "text, not written by a human"
    )


def test_card_without_done_when_fails_with_exit_code_1_and_no_llm_call(monkeypatch, capsys):
    monkeypatch.setattr(config, "STORAGE", "postgres")
    fake_client = ScriptedLLMClient([EXTRACTION_ANSWER])
    use_fake_client(monkeypatch, fake_client)
    card = {"fields": {"summary": "Empty", "description": None}}
    use_fake_jira(monkeypatch, answer_jira_with(200, card))
    calls = record_ingested_snapshots(monkeypatch)

    exit_code = cli.main(["ingest", "--jira", "DRIFT-41"])

    error_lines = capsys.readouterr().err.strip().splitlines()
    assert exit_code == 1
    assert error_lines == [
        (
            "error: card DRIFT-41 has no 'Done when' section: PRDrift reads "
            "the requirements of a card only from it"
        )
    ]
    assert calls == []
    assert fake_client.call_count == 0


@pytest.mark.parametrize(
    ("status_code", "expected_error"),
    [
        (401, "error: Jira rejected the login (401)"),
        (404, "error: card DRIFT-41 not found in Jira (404)"),
    ],
)
def test_jira_error_is_one_line_without_traceback_or_token(
    monkeypatch, capsys, caplog, status_code, expected_error
):
    monkeypatch.setattr(config, "STORAGE", "postgres")
    monkeypatch.setattr(config, "SHOW_TRACEBACK", False)
    use_fake_client(monkeypatch, ScriptedLLMClient([EXTRACTION_ANSWER]))
    use_fake_jira(monkeypatch, answer_jira_with(status_code, {"errorMessages": ["no"]}))

    with caplog.at_level(logging.DEBUG):
        exit_code = cli.main(["ingest", "--jira", "DRIFT-41"])

    error_output = capsys.readouterr().err
    assert exit_code == 1
    assert error_output.startswith(expected_error)
    assert len(error_output.strip().splitlines()) == 1
    assert JIRA_TOKEN not in error_output
    # The log handler writes to the real stderr, which capsys does not see: so no log record may
    # carry a traceback, even at DEBUG (the level of the development mode).
    assert all(record.exc_info is None for record in caplog.records)
    assert JIRA_TOKEN not in caplog.text


def test_traceback_of_an_expected_error_only_when_asked_for(monkeypatch, caplog):
    monkeypatch.setattr(config, "STORAGE", "postgres")
    monkeypatch.setattr(config, "SHOW_TRACEBACK", True)
    use_fake_client(monkeypatch, ScriptedLLMClient([EXTRACTION_ANSWER]))
    use_fake_jira(monkeypatch, answer_jira_with(404, {"errorMessages": ["no"]}))

    with caplog.at_level(logging.DEBUG):
        exit_code = cli.main(["ingest", "--jira", "DRIFT-41"])

    assert exit_code == 1
    [record] = [record for record in caplog.records if record.exc_info is not None]
    assert record.getMessage() == "ingest failed"
    assert JIRA_TOKEN not in caplog.text


def test_jira_timeout_is_one_line(monkeypatch, capsys):
    monkeypatch.setattr(config, "STORAGE", "postgres")
    use_fake_client(monkeypatch, ScriptedLLMClient([EXTRACTION_ANSWER]))

    def handler(request):
        raise httpx.ConnectTimeout("timed out", request=request)

    use_fake_jira(monkeypatch, handler)

    exit_code = cli.main(["ingest", "--jira", "DRIFT-41"])

    assert exit_code == 1
    assert capsys.readouterr().err == (
        "error: Jira did not answer in 20 s for card DRIFT-41; try again later\n"
    )


def test_missing_jira_settings_fail_with_exit_code_1(monkeypatch, capsys):
    monkeypatch.setattr(config, "STORAGE", "postgres")
    monkeypatch.setattr(config, "JIRA_BASE_URL", None)
    monkeypatch.setattr(config, "JIRA_EMAIL", None)
    monkeypatch.setattr(config, "JIRA_API_TOKEN", None)
    use_fake_client(monkeypatch, ScriptedLLMClient([EXTRACTION_ANSWER]))

    exit_code = cli.main(["ingest", "--jira", "DRIFT-41"])

    assert exit_code == 1
    assert "Jira is not set up: PRDRIFT_JIRA_BASE_URL" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("command_line", "expected_error"),
    [
        (["ingest", "--jira", "DRIFT-41", "prd.md"], "give either a PRD file or --jira, not both"),
        (
            ["ingest", "--jira", "DRIFT-41", "--name", "pricing"],
            "--name cannot be used with it",
        ),
        (["ingest", "--jira", "DRIFT"], "argument --jira: a Jira key looks like DRIFT-41"),
        (["ingest"], "give a PRD file or --jira {KEY}"),
    ],
)
def test_wrong_jira_command_line_is_a_usage_error(
    monkeypatch, capsys, command_line, expected_error
):
    monkeypatch.setattr(config, "STORAGE", "postgres")

    with pytest.raises(SystemExit) as exit_info:
        cli.main(command_line)

    assert exit_info.value.code == 2
    assert expected_error in capsys.readouterr().err


def test_jira_with_file_storage_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["ingest", "--jira", "DRIFT-41"])

    assert exit_info.value.code == 2
    assert "--jira needs PRDRIFT_STORAGE=postgres" in capsys.readouterr().err


# prdrift checklist (F-45).

# A Hebrew requirement, written as escapes so the test source stays ASCII.
HEBREW_TEXT = "\u05d4\u05e0\u05d7\u05d4 \u05e9\u05dc 10%"
HEBREW_REQUIREMENT = make_requirement("REQ-001", text=HEBREW_TEXT, quote=HEBREW_TEXT)


def use_checklist_stores(monkeypatch, *states, judged_statuses=()):
    store = VersionStore(*states)
    history = StatusHistory(judged_statuses)
    monkeypatch.setattr(config, "STORAGE", "postgres")
    monkeypatch.setattr(cli, "make_snapshot_store", lambda storage, data_dir: store)
    monkeypatch.setattr(cli, "make_run_history", lambda storage: history)
    return history


def test_checklist_prints_the_markdown_of_the_newest_version(monkeypatch, capsys):
    use_checklist_stores(
        monkeypatch,
        make_state(1, [BIG_ORDERS, GIFT_CARDS], accept(BIG_ORDERS, GIFT_CARDS)),
        judged_statuses=[judge("REQ-001", "DONE", pull_request_number=12)],
    )

    assert cli.main(["checklist", "pricing"]) == 0

    output = capsys.readouterr().out
    assert output.startswith("## Requirements checklist: pricing, version 1\n")
    assert "| REQ-001 | Big orders get 10% off. |" in output
    assert "| DONE |" in output
    assert "PR #12, 2026-11-29 10:00 UTC" in output
    assert "| NOT CHECKED |" in output


def test_checklist_without_an_approved_list_prints_one_line(monkeypatch, capsys):
    use_checklist_stores(monkeypatch, make_state(1, [BIG_ORDERS]))

    assert cli.main(["checklist", "pricing"]) == 0

    assert capsys.readouterr().out == "No approved requirements for pricing.\n"


def test_checklist_out_writes_the_markdown_as_utf_8(tmp_path, monkeypatch, capsys):
    use_checklist_stores(
        monkeypatch, make_state(1, [HEBREW_REQUIREMENT], accept(HEBREW_REQUIREMENT), HEBREW_TEXT)
    )
    out_path = tmp_path / "checklist.md"

    assert cli.main(["checklist", "pricing", "--out", str(out_path)]) == 0

    written = out_path.read_bytes().decode("utf-8")
    assert HEBREW_TEXT in written
    assert "\r\n" not in written
    assert written.endswith("\n")
    output = capsys.readouterr().out
    assert output == f"checklist of pricing written to {out_path}\n"


def test_checklist_out_to_a_missing_folder_exits_1_with_one_line(tmp_path, monkeypatch, capsys):
    use_checklist_stores(monkeypatch, make_state(1, [BIG_ORDERS], accept(BIG_ORDERS)))
    out_path = tmp_path / "missing" / "checklist.md"

    assert cli.main(["checklist", "pricing", "--out", str(out_path)]) == 1

    error_lines = capsys.readouterr().err.splitlines()
    assert len(error_lines) == 1
    assert error_lines[0].startswith(f"error: cannot write {out_path}: ")


def test_checklist_version_builds_an_older_approved_version(monkeypatch, capsys):
    history = use_checklist_stores(
        monkeypatch,
        make_state(1, [BIG_ORDERS], accept(BIG_ORDERS)),
        make_state(2, [BIG_ORDERS, GIFT_CARDS], accept(BIG_ORDERS, GIFT_CARDS)),
    )

    assert cli.main(["checklist", "pricing", "--version", "1"]) == 0

    output = capsys.readouterr().out
    assert "## Requirements checklist: pricing, version 1" in output
    assert "REQ-002" not in output
    assert history.asked_versions == [1]


def test_checklist_of_an_unknown_document_exits_1_with_one_line(monkeypatch, capsys):
    use_checklist_stores(monkeypatch, make_state(1, [BIG_ORDERS], accept(BIG_ORDERS)))

    assert cli.main(["checklist", "checkout"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "error: no document is registered under the name 'checkout'\n"


def test_checklist_of_a_version_never_approved_exits_1(monkeypatch, capsys):
    use_checklist_stores(
        monkeypatch,
        make_state(1, [BIG_ORDERS]),
        make_state(2, [BIG_ORDERS], accept(BIG_ORDERS)),
    )

    assert cli.main(["checklist", "pricing", "--version", "1"]) == 1

    assert capsys.readouterr().err == "error: version 1 of pricing has no approved requirements\n"


def test_checklist_of_a_version_the_document_does_not_have_exits_1(monkeypatch, capsys):
    use_checklist_stores(monkeypatch, make_state(1, [BIG_ORDERS], accept(BIG_ORDERS)))

    assert cli.main(["checklist", "pricing", "--version", "3"]) == 1

    assert "pricing has no version 3" in capsys.readouterr().err


@pytest.mark.parametrize("version_text", ["0", "-1", "two", "\u0661"])
def test_checklist_version_that_is_not_a_number_from_1_is_a_usage_error(
    monkeypatch, capsys, version_text
):
    use_checklist_stores(monkeypatch, make_state(1, [BIG_ORDERS], accept(BIG_ORDERS)))

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["checklist", "pricing", "--version", version_text])

    assert exit_info.value.code == 2
    assert "a version is a number from 1" in capsys.readouterr().err


def test_checklist_with_file_storage_is_a_usage_error(monkeypatch, capsys):
    monkeypatch.setattr(config, "STORAGE", "files")

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["checklist", "pricing"])

    assert exit_info.value.code == 2
    assert "checklist needs PRDRIFT_STORAGE=postgres" in capsys.readouterr().err


def test_checklist_with_hebrew_on_a_windows_console_does_not_crash(monkeypatch):
    use_checklist_stores(
        monkeypatch, make_state(1, [HEBREW_REQUIREMENT], accept(HEBREW_REQUIREMENT), HEBREW_TEXT)
    )
    # A Windows console code page that has no Hebrew letters; main() switches it to UTF-8.
    console_bytes = io.BytesIO()
    console = io.TextIOWrapper(console_bytes, encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", console)

    assert cli.main(["checklist", "pricing"]) == 0

    console.flush()
    assert HEBREW_TEXT in console_bytes.getvalue().decode("utf-8")


def test_main_works_when_the_output_streams_are_not_real_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An IDE, a test runner or a parent program may replace sys.stdout with an object that has
    # no reconfigure(); main() must still run instead of failing with AttributeError.
    output = io.StringIO()
    errors = io.StringIO()
    monkeypatch.setattr(sys, "stdout", output)
    monkeypatch.setattr(sys, "stderr", errors)

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--help"])

    assert exit_info.value.code == 0
    assert "usage:" in output.getvalue()
