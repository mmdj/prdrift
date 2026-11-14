"""Accounting wrapper: every LLM call goes through ask_with_accounting() and leaves one ledger line.

The ledger is a JSON Lines file (one JSON object per line). Lines are only added, never changed
(ADR-0003 §7.5). A line records facts about the call: who, which prompt version, tokens, time,
money, success. It never stores the prompt or the answer text: they may contain client code.
"""

import logging
import statistics
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ValidationError

from prdrift.application.llm_client import LLMAnswer, LLMClient, LLMResponseError
from prdrift.config import DATA_DIR
from prdrift.domain.cost import check_price_is_known, compute_cost_usd
from prdrift.domain.snapshot import compute_sha256

logger = logging.getLogger(__name__)

LEDGER_FILE_NAME = "ledger.jsonl"
# Read when a function is called, not when it is defined, so tests can point it to a temporary
# folder (tests/conftest.py) and never write into the real ledger.
LEDGER_PATH = DATA_DIR / LEDGER_FILE_NAME
# One tenant until PRDrift serves several companies. The column exists from the first line, so
# the old lines stay usable then (ADR-0003 §7.2).
LOCAL_TENANT_ID = "local"


class LedgerEntry(BaseModel):
    """One ledger line: the facts of one LLM call (ADR-0003 §7.1)."""

    # When the call ended, UTC, ISO 8601: "2026-10-14T18:30:00.123456+00:00".
    timestamp: str
    # Groups the calls of one program run, e.g. extraction and check of one PR.
    run_id: str
    tenant_id: str
    provider: str
    # The requested model name; model_version is the name the provider reported back.
    model: str
    model_version: str | None
    prompt_name: str
    prompt_version: str
    # SHA-256 of the prompt text: shows that two calls had the same input without storing it.
    input_hash: str
    # None when the provider did not report them or no answer came back.
    input_tokens: int | None
    output_tokens: int | None
    # Prompt-cache tokens (see LLMAnswer). Not in cost_usd yet: no request asks for caching.
    cache_read_input_tokens: int | None
    cache_write_input_tokens: int | None
    # Wall-clock time of the whole call, measured here, also when it failed.
    duration_ms: int
    # None for free providers and calls without token counts (domain/cost.py).
    cost_usd: float | None
    stop_reason: str | None
    ok: bool
    # The exception class name when ok is False, e.g. "ValidationError" or "LLMProviderError".
    error_type: str | None


def new_run_id() -> str:
    """Return a new random run id: a uuid4 as 32 hex characters."""
    return uuid.uuid4().hex


def ask_with_accounting[ModelT: BaseModel](
    llm_client: LLMClient,
    prompt: str,
    response_model: type[ModelT],
    prompt_name: str,
    prompt_version: str,
    run_id: str,
    # "*": run_entries has no default on purpose. A caller that forgot it would make a run look
    # cheaper than it was, so forgetting it must be a TypeError, not a silent undercount.
    *,
    run_entries: list[LedgerEntry],
    ledger_path: Path | None = None,
) -> ModelT:
    """Ask the model, validate its answer into response_model and write one ledger line.

    Any failure (provider error, cut answer, answer that breaks the schema) is written with
    ok=False and then raised again unchanged, so the caller sees the same exception.
    The same entry is added to run_entries, the run's own list in memory: the caller sums it for
    the run's cost, so a ledger line that could not be written does not change that cost.
    ledger_path None means the default ledger, LEDGER_PATH.
    """
    # Fail fast before paying: a paid model without a price stops here, not after the call.
    check_price_is_known(llm_client.provider, llm_client.model)
    json_schema = response_model.model_json_schema()
    answer: LLMAnswer | None = None
    error: BaseException | None = None
    start_time = time.perf_counter()
    try:
        answer = llm_client.ask_for_json(prompt, json_schema)
        # Validation is part of the call: an answer that breaks the schema is a failed call.
        # The share of such answers is one of the main differences between providers.
        return response_model.model_validate_json(answer.text)
    # BaseException, not Exception: Ctrl+C during a call (KeyboardInterrupt) must be written as
    # a failed call too, not as ok=True by the finally block below.
    except BaseException as call_error:
        error = call_error
        if isinstance(call_error, LLMResponseError):
            # A cut or refused answer still came back and its tokens are paid.
            answer = call_error.answer
        raise
    finally:
        # Runs on success and on failure, after the return value or the exception is ready.
        entry = make_ledger_entry(
            llm_client=llm_client,
            prompt=prompt,
            prompt_name=prompt_name,
            prompt_version=prompt_version,
            run_id=run_id,
            answer=answer,
            error=error,
            duration_ms=round((time.perf_counter() - start_time) * 1000),
        )
        # Before the file write, which may fail, and for failed calls too: their tokens are paid.
        run_entries.append(entry)
        # Only paid calls: a free provider (Groq) may report cache tokens, but costs nothing anyway.
        has_cache_tokens = bool(entry.cache_read_input_tokens or entry.cache_write_input_tokens)
        if has_cache_tokens and entry.cost_usd is not None:
            logger.warning(
                "cost_usd of this call ignores its prompt-cache tokens: add cache prices to "
                "domain/cost.py before turning caching on"
            )
        try:
            append_ledger_entry(entry, ledger_path)
        except OSError:
            # The call is already paid: losing its answer (or its real error) would make us pay
            # twice. So the run goes on, and the whole line goes to the log, where the fact survives.
            logger.exception("ledger write failed; lost ledger line: %s", entry.model_dump_json())


def make_ledger_entry(
    # "*": every argument must be passed by name, so two strings such as prompt_name and
    # prompt_version can never swap places by accident.
    *,
    llm_client: LLMClient,
    prompt: str,
    prompt_name: str,
    prompt_version: str,
    run_id: str,
    answer: LLMAnswer | None,
    error: BaseException | None,
    duration_ms: int,
) -> LedgerEntry:
    """Return the ledger line of one call; answer is None when no answer came back at all."""
    input_tokens = answer.input_tokens if answer else None
    output_tokens = answer.output_tokens if answer else None
    return LedgerEntry(
        timestamp=datetime.now(UTC).isoformat(),
        run_id=run_id,
        tenant_id=LOCAL_TENANT_ID,
        provider=llm_client.provider,
        model=llm_client.model,
        model_version=answer.model_version if answer else None,
        prompt_name=prompt_name,
        prompt_version=prompt_version,
        input_hash=compute_sha256(prompt.encode("utf-8")),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_input_tokens=answer.cache_read_input_tokens if answer else None,
        cache_write_input_tokens=answer.cache_write_input_tokens if answer else None,
        duration_ms=duration_ms,
        cost_usd=compute_cost_usd(
            llm_client.provider, llm_client.model, input_tokens, output_tokens
        ),
        stop_reason=answer.stop_reason if answer else None,
        ok=error is None,
        error_type=type(error).__name__ if error else None,
    )


def append_ledger_entry(entry: LedgerEntry, ledger_path: Path | None = None) -> None:
    """Add one entry as one JSON line at the end of the ledger; create its folder if missing."""
    if ledger_path is None:
        ledger_path = LEDGER_PATH
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with ledger_path.open("a", encoding="utf-8") as ledger_file:
        ledger_file.write(entry.model_dump_json() + "\n")


def read_ledger(ledger_path: Path | None = None) -> list[LedgerEntry]:
    """Return all valid ledger entries in file order; skip a broken line with a warning."""
    if ledger_path is None:
        ledger_path = LEDGER_PATH
    if not ledger_path.is_file():
        return []
    entries = []
    lines = ledger_path.read_text(encoding="utf-8").splitlines()
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            entries.append(LedgerEntry.model_validate_json(line))
        except ValidationError:
            # A program killed in the middle of a write leaves a cut last line, and a hand edit
            # can break any line. One bad line must not hide all the others, or fail a check
            # whose LLM call is already paid.
            logger.warning("ledger %s: line %d is broken, skipped", ledger_path, line_number)
    return entries


class LedgerTotals(BaseModel):
    """Sums over a group of ledger entries: the calls of one run, or of one provider and model."""

    call_count: int
    failed_call_count: int
    # Calls without token counts add 0.
    input_tokens: int
    output_tokens: int
    # Sum over the priced calls; None when no call in the group has a price (a free provider).
    cost_usd: float | None
    total_duration_ms: int
    median_duration_ms: float


def sum_ledger_entries(entries: list[LedgerEntry]) -> LedgerTotals:
    """Add up calls, tokens, money and time of the entries; the list must not be empty."""
    if not entries:
        raise ValueError("No ledger entries to sum")
    costs = [entry.cost_usd for entry in entries if entry.cost_usd is not None]
    durations = [entry.duration_ms for entry in entries]
    return LedgerTotals(
        call_count=len(entries),
        failed_call_count=sum(1 for entry in entries if not entry.ok),
        input_tokens=sum(entry.input_tokens or 0 for entry in entries),
        output_tokens=sum(entry.output_tokens or 0 for entry in entries),
        cost_usd=sum(costs) if costs else None,
        total_duration_ms=sum(durations),
        # Median, not mean: one slow "cold start" call would pull the mean far up.
        median_duration_ms=statistics.median(durations),
    )
