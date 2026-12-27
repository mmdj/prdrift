"""Accounting wrapper: every LLM call goes through ask_with_accounting() and leaves one ledger entry.

A run's embeddings go through an AccountedEmbedder and leave one entry for the whole run
(ADR-0023 point 8): an embedding is not an LLM call, but it can cost money too.

The ledger is where the entries go: a JSON Lines file (one JSON object per line, the default) or
the Postgres table llm_calls, both behind the Ledger port below. Entries are only added, never
changed (ADR-0003 §7.5). An entry records facts about the call: who, which prompt version, tokens,
time, money, success. It never stores the prompt or the answer text: they may contain client code.

The port lives here and not in a file of its own, because it speaks in LedgerEntry and
LedgerTotals; the file ledger stays here too, next to the functions that read and write the file.
"""

import hashlib
import logging
import statistics
import time
import uuid
from abc import abstractmethod
from collections import defaultdict
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, ValidationError

from prdrift.application.embedder import Embedder
from prdrift.application.llm_client import LLMAnswer, LLMClient, LLMResponseError
from prdrift.application.storage_errors import StorageWriteError
from prdrift.domain.cost import (
    EmbeddingCost,
    check_embedding_price_is_known,
    check_price_is_known,
    compute_cost_usd,
    compute_embedding_cost_usd,
)
from prdrift.domain.snapshot import compute_sha256

logger = logging.getLogger(__name__)

# The file ledger's name inside the data folder; the entry points build its path.
LEDGER_FILE_NAME = "ledger.jsonl"
# One tenant until PRDrift serves several companies. The column exists from the first line, so
# the old lines stay usable then (ADR-0003 §7.2).
LOCAL_TENANT_ID = "local"
# The prompt name of an embedding entry: embeddings have no prompt file.
EMBEDDING_PROMPT_NAME = "embeddings"
EMBEDDING_PROMPT_VERSION = "none"

# "llm": one call of a language model with a prompt. "embedding": the embeddings of one run.
CallKind = Literal["llm", "embedding"]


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
    # The defaults below keep the lines written before embeddings were counted valid.
    call_kind: CallKind = "llm"
    # How many texts an embedding entry sent to the model; None for an LLM call.
    text_count: int | None = None
    # Set when input_tokens is an estimate, and says how it was made.
    token_count_note: str | None = None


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


# (call kind, provider, model) → the totals of its calls, for "prdrift ledger". The kind keeps
# embeddings apart from LLM calls (ADR-0023 point 8).
TotalsByModel = dict[tuple[CallKind, str, str], LedgerTotals]


class Ledger(Protocol):
    """Anything that can keep ledger entries and add them up per provider and model."""

    @abstractmethod
    def append_entry(self, entry: LedgerEntry) -> None:
        """Add one entry; raise StorageWriteError when it cannot be written."""
        ...

    @abstractmethod
    def sum_by_model(self, tenant_id: str) -> TotalsByModel:
        """Return the totals of the tenant's calls per (call kind, provider, model), sorted."""
        ...


class JsonLinesLedger:
    """The ledger as one JSON Lines file (the Ledger port); the default storage."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def append_entry(self, entry: LedgerEntry) -> None:
        """Add the entry as the last line of the file."""
        try:
            append_ledger_entry(entry, self.path)
        except OSError as error:
            raise StorageWriteError(f"cannot write the ledger file {self.path}") from error

    def sum_by_model(self, tenant_id: str) -> TotalsByModel:
        """Return the totals of the tenant's lines per (call kind, provider, model)."""
        entries = [entry for entry in read_ledger(self.path) if entry.tenant_id == tenant_id]
        return sum_entries_by_model(entries)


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
    # "*": run_entries and ledger have no default on purpose. A caller that forgot run_entries
    # would make a run look cheaper than it was; one that forgot ledger would write to the file
    # while PRDRIFT_STORAGE=postgres, and "prdrift ledger" would never show the call. So
    # forgetting either one is a TypeError, not a silent undercount.
    *,
    run_entries: list[LedgerEntry],
    ledger: Ledger,
) -> ModelT:
    """Ask the model, validate its answer into response_model and write one ledger entry.

    Any failure (provider error, cut answer, answer that breaks the schema) is written with
    ok=False and then raised again unchanged, so the caller sees the same exception.
    The same entry is added to run_entries, the run's own list in memory: the caller sums it for
    the run's cost, so an entry that could not be written does not change that cost.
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
        # Before the ledger write, which may fail, and for failed calls too: their tokens are paid.
        run_entries.append(entry)
        # Only paid calls: a free provider (Groq) may report cache tokens, but costs nothing anyway.
        has_cache_tokens = bool(entry.cache_read_input_tokens or entry.cache_write_input_tokens)
        if has_cache_tokens and entry.cost_usd is not None:
            logger.warning(
                "cost_usd of this call ignores its prompt-cache tokens: add cache prices to "
                "domain/cost.py before turning caching on"
            )
        try:
            ledger.append_entry(entry)
        except StorageWriteError:
            # The call is already paid: losing its answer (or its real error) would make us pay
            # twice. So the run goes on, and the whole entry goes to the log, where the fact
            # survives (a full disk, or a database that went down in the middle of the run).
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


def append_ledger_entry(entry: LedgerEntry, ledger_path: Path) -> None:
    """Add one entry as one JSON line at the end of the ledger; create its folder if missing."""
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with ledger_path.open("a", encoding="utf-8") as ledger_file:
        ledger_file.write(entry.model_dump_json() + "\n")


def iterate_ledger_entries(ledger_path: Path) -> Iterator[LedgerEntry]:
    """Yield the valid ledger entries in file order, one line at a time; skip a broken line.

    A generator: the file is read line by line while the caller asks for the next entry, so
    "prdrift import-ledger" never holds a large ledger in memory at once.
    """
    if not ledger_path.is_file():
        return
    with ledger_path.open(encoding="utf-8") as ledger_file:
        for line_number, line in enumerate(ledger_file, start=1):
            if not line.strip():
                continue
            try:
                yield LedgerEntry.model_validate_json(line)
            except ValidationError:
                # A program killed in the middle of a write leaves a cut last line, and a hand
                # edit can break any line. One bad line must not hide all the others, or fail a
                # check whose LLM call is already paid.
                logger.warning("ledger %s: line %d is broken, skipped", ledger_path, line_number)


def read_ledger(ledger_path: Path) -> list[LedgerEntry]:
    """Return all valid ledger entries in file order; skip a broken line with a warning."""
    return list(iterate_ledger_entries(ledger_path))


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


def sum_entries_by_model(entries: list[LedgerEntry]) -> TotalsByModel:
    """Return the totals of the entries per (call kind, provider, model), sorted by all three."""
    # defaultdict(list): a missing key starts as an empty list, so append() always works.
    entries_by_model: defaultdict[tuple[CallKind, str, str], list[LedgerEntry]] = defaultdict(list)
    for entry in entries:
        entries_by_model[(entry.call_kind, entry.provider, entry.model)].append(entry)
    return {
        provider_and_model: sum_ledger_entries(model_entries)
        for provider_and_model, model_entries in sorted(entries_by_model.items())
    }


def choose_entries_of_kind(entries: list[LedgerEntry], call_kind: CallKind) -> list[LedgerEntry]:
    """Return the entries of one kind, in order: a run's LLM calls or its embeddings."""
    return [entry for entry in entries if entry.call_kind == call_kind]


def summarize_embedding_costs(run_entries: list[LedgerEntry]) -> list[EmbeddingCost]:
    """Return the cost of the run's embeddings per model, in the order first used; [] for none.

    Only the code search of a PR over the size cap embeds texts, with one model for its queries
    and its code. The costs are kept per model all the same, so a cost never has a wrong name.
    """
    entries_by_model: dict[tuple[str, str], list[LedgerEntry]] = {}
    for entry in choose_entries_of_kind(run_entries, "embedding"):
        entries_by_model.setdefault((entry.provider, entry.model), []).append(entry)
    return [
        EmbeddingCost(provider=provider, model=model, cost_usd=sum_ledger_entries(entries).cost_usd)
        for (provider, model), entries in entries_by_model.items()
    ]


class AccountedEmbedder(Embedder):
    """The embedder of one run: counts what every embed() sends, for one ledger entry at the end.

    A run makes one of these around the shared embedder and calls write_ledger_entry() when its
    embeddings are done. One entry per run, not per request: the code of a large PR is hundreds of
    requests, and the question a ledger answers is what the run's embeddings cost.
    """

    def __init__(self, embedder: Embedder, run_id: str) -> None:
        """Wrap the embedder; ValueError if it is a paid model without a price."""
        # Fail fast before paying, as in ask_with_accounting(): not when the entry is written.
        check_embedding_price_is_known(embedder.provider, embedder.model_name)
        self.embedder = embedder
        self.run_id = run_id
        self.provider = embedder.provider
        self.model_name = embedder.model_name
        self.max_text_bytes = embedder.max_text_bytes
        self.call_count = 0
        self.text_count = 0
        self.input_tokens: int | None = 0
        self.token_count_notes: list[str] = []
        self.duration_ms = 0
        # The type of the first failure; one failed request makes the run's entry ok=False.
        self.error_type: str | None = None
        # sha256 over every text sent, in order: shows that two runs embedded the same input.
        self.input_hasher = hashlib.sha256()

    def close(self) -> None:
        """Leave the wrapped embedder open: the run only borrows it, its owner closes it.

        The wrapper lives for one run, the embedder it wraps is shared by many runs. Closing it
        here would close the HTTP client of the Cloudflare embedder for every later run, so the
        code that made the embedder calls its close().
        """
        # An explicit return: an empty body would make the method abstract for mypy.
        return

    @property
    def model_revision(self) -> str:
        """Return the revision of the wrapped embedder."""
        return self.embedder.model_revision

    @property
    def vector_size(self) -> int:
        """Return the vector size of the wrapped embedder."""
        return self.embedder.vector_size

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return the wrapped embedder's vectors and add what this call sent to the run's count."""
        self.call_count += 1
        for text in texts:
            # A NUL between texts: ["ab", "c"] and ["a", "bc"] must not give the same hash.
            self.input_hasher.update(text.encode("utf-8", errors="replace") + b"\0")
        start_time = time.perf_counter()
        try:
            embedded = self.embedder.embed_and_count(texts)
        # BaseException, as in ask_with_accounting(): Ctrl+C is a failed call too.
        except BaseException as error:
            if self.error_type is None:
                self.error_type = type(error).__name__
            raise
        finally:
            self.duration_ms += round((time.perf_counter() - start_time) * 1000)
        usage = embedded.usage
        self.text_count += usage.text_count
        if usage.input_tokens is None or self.input_tokens is None:
            # One request without a count makes the run's count unknown, never too small.
            self.input_tokens = None
        else:
            self.input_tokens += usage.input_tokens
        if usage.token_count_note and usage.token_count_note not in self.token_count_notes:
            self.token_count_notes.append(usage.token_count_note)
        return embedded.vectors

    def make_ledger_entry(self) -> LedgerEntry:
        """Return the ledger entry of everything this run embedded so far."""
        try:
            model_version: str | None = self.embedder.model_revision
        # The revision of a local model needs the model loaded; a run whose model failed to load
        # still gets its entry, without the revision.
        except Exception:  # noqa: BLE001
            model_version = None
        return LedgerEntry(
            timestamp=datetime.now(UTC).isoformat(),
            run_id=self.run_id,
            tenant_id=LOCAL_TENANT_ID,
            provider=self.provider,
            model=self.model_name,
            model_version=model_version,
            prompt_name=EMBEDDING_PROMPT_NAME,
            prompt_version=EMBEDDING_PROMPT_VERSION,
            input_hash=self.input_hasher.hexdigest(),
            input_tokens=self.input_tokens,
            output_tokens=None,
            cache_read_input_tokens=None,
            cache_write_input_tokens=None,
            duration_ms=self.duration_ms,
            cost_usd=compute_embedding_cost_usd(self.provider, self.model_name, self.input_tokens),
            stop_reason=None,
            ok=self.error_type is None,
            error_type=self.error_type,
            call_kind="embedding",
            text_count=self.text_count,
            token_count_note="; ".join(self.token_count_notes) or None,
        )

    def write_ledger_entry(
        self, *, run_entries: list[LedgerEntry], ledger: Ledger
    ) -> LedgerEntry | None:
        """Add the run's embedding entry to run_entries and the ledger; None if nothing was embedded.

        A failed ledger write is logged with the whole entry, as for an LLM call: the vectors are
        already made, and the run goes on.
        """
        if self.call_count == 0:
            return None
        entry = self.make_ledger_entry()
        run_entries.append(entry)
        try:
            ledger.append_entry(entry)
        except StorageWriteError:
            logger.exception("ledger write failed; lost ledger line: %s", entry.model_dump_json())
        return entry
