import json
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from prdrift.application.accounting import (
    JsonLinesLedger,
    LedgerEntry,
    ask_with_accounting,
    iterate_ledger_entries,
    new_run_id,
    read_ledger,
)
from prdrift.application.llm_client import (
    LLMAnswer,
    LLMClient,
    LLMProviderError,
    LLMResponseError,
)
from prdrift.application.storage_errors import StorageWriteError
from prdrift.domain.snapshot import compute_sha256
from tests.fakes import FakeLLMClient


class Answer(BaseModel):
    """A tiny response model: the wrapper validates the fake's text into it."""

    items: list[str]


PROMPT = "List the items."


def ask(
    llm_client: LLMClient,
    ledger_path: Path,
    run_id: str = "run-1",
    run_entries: list[LedgerEntry] | None = None,
) -> Answer:
    """Call the wrapper with fixed prompt names; a test that does not read run_entries skips it."""
    if run_entries is None:
        run_entries = []
    return ask_with_accounting(
        llm_client,
        PROMPT,
        Answer,
        "list_items",
        "v1",
        run_id,
        run_entries=run_entries,
        ledger=JsonLinesLedger(ledger_path),
    )


def make_opus_fake(**fake_options) -> FakeLLMClient:
    return FakeLLMClient(
        '{"items": ["a"]}',
        provider="anthropic",
        model="claude-opus-5-5",
        input_tokens=1_000,
        output_tokens=200,
        **fake_options,
    )


def test_successful_call_writes_one_line_with_all_fields(tmp_path):
    ledger_path = tmp_path / "data" / "ledger.jsonl"

    result = ask(make_opus_fake(), ledger_path)

    assert result == Answer(items=["a"])
    [entry] = read_ledger(ledger_path)
    assert entry.run_id == "run-1"
    assert entry.tenant_id == "local"
    assert (entry.provider, entry.model) == ("anthropic", "claude-opus-5-5")
    assert (entry.prompt_name, entry.prompt_version) == ("list_items", "v1")
    assert entry.input_hash == compute_sha256(PROMPT.encode("utf-8"))
    assert (entry.input_tokens, entry.output_tokens) == (1_000, 200)
    # 1000 input tokens at $4/M + 200 output tokens at $20/M = 0.004 + 0.004.
    assert entry.cost_usd == pytest.approx(0.008)
    assert entry.stop_reason == "stop"
    assert entry.ok is True
    assert entry.error_type is None
    assert entry.duration_ms >= 0
    assert entry.timestamp.endswith("+00:00")


def test_ledger_never_stores_the_prompt_or_the_answer(tmp_path):
    ledger_path = tmp_path / "ledger.jsonl"

    ask(make_opus_fake(), ledger_path)

    ledger_text = ledger_path.read_text(encoding="utf-8")
    assert PROMPT not in ledger_text
    assert '"items"' not in ledger_text


def test_failed_call_writes_a_failed_line_and_raises_the_same_error(tmp_path):
    ledger_path = tmp_path / "ledger.jsonl"
    provider_error = LLMProviderError("rate limited", status_code=429)

    with pytest.raises(LLMProviderError) as error_info:
        ask(make_opus_fake(error=provider_error), ledger_path)

    assert error_info.value is provider_error
    [entry] = read_ledger(ledger_path)
    assert entry.ok is False
    assert entry.error_type == "LLMProviderError"
    assert (entry.input_tokens, entry.output_tokens, entry.cost_usd) == (None, None, None)


def test_answer_that_breaks_the_schema_is_a_failed_call_with_tokens(tmp_path):
    ledger_path = tmp_path / "ledger.jsonl"
    fake_client = FakeLLMClient(
        '{"things": []}',
        provider="anthropic",
        model="claude-opus-5-5",
        input_tokens=1_000,
        output_tokens=200,
    )

    with pytest.raises(ValidationError):
        ask(fake_client, ledger_path)

    [entry] = read_ledger(ledger_path)
    assert entry.ok is False
    assert entry.error_type == "ValidationError"
    # The model did answer, so its tokens were paid and are recorded.
    assert (entry.input_tokens, entry.output_tokens) == (1_000, 200)
    assert entry.cost_usd == pytest.approx(0.008)


def test_cut_answer_keeps_its_paid_tokens_in_the_ledger(tmp_path):
    ledger_path = tmp_path / "ledger.jsonl"
    cut_answer = LLMAnswer(
        text='{"items": [',
        provider="anthropic",
        model="claude-opus-5-5",
        input_tokens=1_000,
        output_tokens=16_000,
        duration_ms=50_000,
        stop_reason="max_tokens",
    )
    cut_error = LLMResponseError("cut off", cut_answer)

    with pytest.raises(LLMResponseError):
        ask(make_opus_fake(error=cut_error), ledger_path)

    [entry] = read_ledger(ledger_path)
    assert entry.error_type == "LLMResponseError"
    assert entry.stop_reason == "max_tokens"
    assert entry.output_tokens == 16_000


def test_two_calls_write_two_lines_in_order(tmp_path):
    ledger_path = tmp_path / "ledger.jsonl"

    ask(make_opus_fake(), ledger_path, run_id="first")
    ask(make_opus_fake(), ledger_path, run_id="second")

    assert [entry.run_id for entry in read_ledger(ledger_path)] == ["first", "second"]
    # One JSON object per line: the format other tools can read line by line.
    lines = ledger_path.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["run_id"] for line in lines] == ["first", "second"]


def test_model_without_a_price_stops_before_the_call(tmp_path):
    ledger_path = tmp_path / "ledger.jsonl"
    fake_client = FakeLLMClient('{"items": []}', provider="anthropic", model="claude-typo")

    with pytest.raises(ValueError, match="No price"):
        ask(fake_client, ledger_path)

    assert fake_client.call_count == 0
    assert read_ledger(ledger_path) == []


def test_run_ids_are_new_each_time():
    assert new_run_id() != new_run_id()


def test_interrupted_call_is_not_written_as_ok(tmp_path):
    ledger_path = tmp_path / "ledger.jsonl"

    with pytest.raises(KeyboardInterrupt):
        ask(make_opus_fake(error=KeyboardInterrupt()), ledger_path)

    [entry] = read_ledger(ledger_path)
    assert entry.ok is False
    assert entry.error_type == "KeyboardInterrupt"


class CachedAnswerClient(LLMClient):
    """A client whose answer reports prompt-cache tokens and the model name the provider used."""

    provider = "anthropic"
    model = "claude-opus-5-5"

    def ask_for_json(self, prompt: str, json_schema: dict[str, Any]) -> LLMAnswer:
        return LLMAnswer(
            text='{"items": []}',
            provider=self.provider,
            model=self.model,
            input_tokens=100,
            output_tokens=20,
            duration_ms=5,
            stop_reason="end_turn",
            model_version="claude-opus-5-5-served",
            cache_read_input_tokens=900,
            cache_write_input_tokens=0,
        )


def test_served_model_and_cache_tokens_are_recorded_with_a_warning(tmp_path, caplog):
    ledger_path = tmp_path / "ledger.jsonl"

    ask(CachedAnswerClient(), ledger_path)

    [entry] = read_ledger(ledger_path)
    assert entry.model_version == "claude-opus-5-5-served"
    assert (entry.cache_read_input_tokens, entry.cache_write_input_tokens) == (900, 0)
    # The cost covers base tokens only, so the log must say that cache tokens are not priced.
    assert "ignores its prompt-cache tokens" in caplog.text


def test_failed_ledger_write_keeps_the_answer_and_logs_the_line(tmp_path, caplog):
    # A folder in place of the ledger file: opening it for writing fails with an OSError.
    ledger_path = tmp_path / "ledger.jsonl"
    ledger_path.mkdir()

    result = ask(make_opus_fake(), ledger_path, run_id="paid-call")

    assert result == Answer(items=["a"])
    assert "ledger write failed" in caplog.text
    assert '"run_id":"paid-call"' in caplog.text


def test_failed_ledger_write_keeps_the_original_error(tmp_path):
    ledger_path = tmp_path / "ledger.jsonl"
    ledger_path.mkdir()
    provider_error = LLMProviderError("server error", status_code=503)

    with pytest.raises(LLMProviderError):
        ask(make_opus_fake(error=provider_error), ledger_path)


def test_forgetting_the_ledger_is_an_error_not_a_silent_file_write(tmp_path):
    with pytest.raises(TypeError, match="ledger"):
        # The missing argument is the test.
        ask_with_accounting(  # type: ignore[call-arg]
            make_opus_fake(), PROMPT, Answer, "list_items", "v1", "run-1", run_entries=[]
        )


def test_the_entry_in_memory_is_the_same_as_the_ledger_line(tmp_path):
    ledger_path = tmp_path / "ledger.jsonl"
    run_entries: list[LedgerEntry] = []

    ask(make_opus_fake(), ledger_path, run_entries=run_entries)
    ask(make_opus_fake(), ledger_path, run_entries=run_entries)

    assert run_entries == read_ledger(ledger_path)
    assert len(run_entries) == 2


def test_a_failed_call_is_in_memory_too(tmp_path):
    run_entries: list[LedgerEntry] = []
    schema_breaking_client = FakeLLMClient(
        '{"things": []}',
        provider="anthropic",
        model="claude-opus-5-5",
        input_tokens=1_000,
        output_tokens=200,
    )

    with pytest.raises(ValidationError):
        ask(schema_breaking_client, tmp_path / "ledger.jsonl", run_entries=run_entries)

    # The model answered, so the tokens are paid and must count in the run's cost.
    [entry] = run_entries
    assert entry.ok is False
    assert entry.cost_usd == pytest.approx(0.008)


def test_a_failed_ledger_write_still_keeps_the_entry_in_memory(tmp_path):
    ledger_path = tmp_path / "ledger.jsonl"
    ledger_path.mkdir()
    run_entries: list[LedgerEntry] = []

    ask(make_opus_fake(), ledger_path, run_entries=run_entries)

    [entry] = run_entries
    assert entry.cost_usd == pytest.approx(0.008)


def test_forgetting_run_entries_is_an_error_not_a_silent_undercount(tmp_path):
    with pytest.raises(TypeError, match="run_entries"):
        # The missing arguments are the test.
        ask_with_accounting(  # type: ignore[call-arg]
            make_opus_fake(), PROMPT, Answer, "list_items", "v1", "run-1"
        )


def test_broken_ledger_line_is_skipped_with_a_warning(tmp_path, caplog):
    ledger_path = tmp_path / "ledger.jsonl"
    ask(FakeLLMClient('{"items": ["a"]}'), ledger_path, run_id="before")
    # A line cut in the middle of a write, as a killed program leaves it.
    with ledger_path.open("a", encoding="utf-8") as ledger_file:
        ledger_file.write('{"timestamp": "2026-10-28T\n')
    ask(FakeLLMClient('{"items": ["a"]}'), ledger_path, run_id="after")

    entries = read_ledger(ledger_path)

    assert [entry.run_id for entry in entries] == ["before", "after"]
    assert "line 2 is broken, skipped" in caplog.text


def test_file_ledger_turns_a_failed_write_into_the_storage_error(tmp_path):
    ledger_path = tmp_path / "ledger.jsonl"
    ledger_path.mkdir()
    ask(make_opus_fake(), tmp_path / "other.jsonl", run_id="paid-call")
    [entry] = read_ledger(tmp_path / "other.jsonl")

    with pytest.raises(StorageWriteError, match="cannot write the ledger file"):
        JsonLinesLedger(ledger_path).append_entry(entry)


def test_file_ledger_sums_only_the_tenants_lines(tmp_path):
    ledger_path = tmp_path / "ledger.jsonl"
    ask(make_opus_fake(), ledger_path, run_id="ours")
    [entry] = read_ledger(ledger_path)
    JsonLinesLedger(ledger_path).append_entry(entry.model_copy(update={"tenant_id": "other"}))

    totals_by_model = JsonLinesLedger(ledger_path).sum_by_model("local")

    [totals] = totals_by_model.values()
    assert totals.call_count == 1


def test_ledger_lines_are_read_one_at_a_time(tmp_path):
    ledger_path = tmp_path / "ledger.jsonl"
    ask(FakeLLMClient('{"items": ["a"]}'), ledger_path, run_id="first")
    ask(FakeLLMClient('{"items": ["a"]}'), ledger_path, run_id="second")

    entries = iterate_ledger_entries(ledger_path)

    # A generator, not a list: import-ledger never holds the whole file in memory.
    assert isinstance(entries, Generator)
    assert next(entries).run_id == "first"


def test_missing_ledger_file_yields_no_lines(tmp_path):
    assert list(iterate_ledger_entries(tmp_path / "no-such-ledger.jsonl")) == []
