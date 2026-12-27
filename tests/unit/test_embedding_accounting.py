"""Tests for the ledger entry of a run's embeddings (ADR-0023 point 8)."""

import logging
from collections.abc import Sequence

import pytest

from prdrift.application.accounting import (
    AccountedEmbedder,
    JsonLinesLedger,
    LedgerEntry,
    choose_entries_of_kind,
    new_run_id,
    read_ledger,
    sum_entries_by_model,
    summarize_embedding_costs,
)
from prdrift.application.embedder import (
    EmbeddedTexts,
    EmbeddingServiceError,
    EmbeddingUsage,
)
from prdrift.application.storage_errors import StorageWriteError
from prdrift.domain.cost import EmbeddingCost
from prdrift.entrypoints.cli import format_embedding_summary, format_ledger_line
from tests.fakes import FakeEmbedder


class FakeCloudEmbedder(FakeEmbedder):
    """A FakeEmbedder that reports tokens like Cloudflare: one token per character."""

    provider = "cloudflare"

    def __init__(self, token_count_note: str | None = None) -> None:
        super().__init__(
            model_name="cloudflare:@cf/baai/bge-m3", model_revision="cloudflare-2026-12"
        )
        self.token_count_note = token_count_note

    def embed_and_count(self, texts: Sequence[str]) -> EmbeddedTexts:
        distinct_texts = {text for text in texts if text.strip()}
        usage = EmbeddingUsage(
            text_count=len(distinct_texts),
            input_tokens=sum(len(text) for text in distinct_texts),
            token_count_note=self.token_count_note,
        )
        return EmbeddedTexts(vectors=self.embed(texts), usage=usage)


class FailingEmbedder(FakeEmbedder):
    """An embedder whose service is down."""

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        raise EmbeddingServiceError("Cloudflare Workers AI is busy or down (HTTP 503)")


class BrokenLedger:
    """A ledger whose storage is down."""

    def append_entry(self, entry: LedgerEntry) -> None:
        raise StorageWriteError("cannot write")

    def sum_by_model(self, tenant_id: str):
        return {}


def test_several_embed_calls_of_a_run_make_one_entry(tmp_path):
    ledger = JsonLinesLedger(tmp_path / "ledger.jsonl")
    run_entries: list[LedgerEntry] = []
    run_id = new_run_id()
    embedder = AccountedEmbedder(FakeCloudEmbedder(), run_id)

    embedder.embed(["abc", "abc", "  "])
    embedder.embed(["defgh"])
    entry = embedder.write_ledger_entry(run_entries=run_entries, ledger=ledger)

    assert entry is not None
    assert read_ledger(ledger.path) == run_entries == [entry]
    assert entry.call_kind == "embedding"
    assert entry.run_id == run_id
    assert (entry.provider, entry.model) == ("cloudflare", "cloudflare:@cf/baai/bge-m3")
    assert entry.model_version == "cloudflare-2026-12"
    # The repeat and the blank text were not sent.
    assert entry.text_count == 2
    assert entry.input_tokens == 3 + 5
    assert entry.output_tokens is None
    # Cloudflare's free plan: free, not a measured price.
    assert entry.cost_usd is None
    assert entry.ok
    assert entry.token_count_note is None


def test_a_paid_model_without_a_price_is_refused_before_it_embeds_anything():
    embedder = FakeEmbedder(model_name="voyage:voyage-9")
    embedder.provider = "voyage"

    with pytest.raises(ValueError, match="No price for voyage/voyage:voyage-9"):
        AccountedEmbedder(embedder, new_run_id())
    assert embedder.calls == []


def test_the_local_model_costs_zero_and_has_no_token_count(tmp_path):
    ledger = JsonLinesLedger(tmp_path / "ledger.jsonl")
    embedder = AccountedEmbedder(FakeEmbedder(), new_run_id())

    embedder.embed(["abc", "def"])
    entry = embedder.write_ledger_entry(run_entries=[], ledger=ledger)

    assert entry is not None
    assert (entry.provider, entry.text_count, entry.input_tokens) == ("local", 2, None)
    assert entry.cost_usd == 0.0


def test_an_estimated_token_count_says_how(tmp_path):
    embedder = AccountedEmbedder(FakeCloudEmbedder("estimated: one token per character"), "1" * 32)

    embedder.embed(["abc"])
    embedder.embed(["def"])
    entry = embedder.make_ledger_entry()

    # Said once, though two calls made the same estimate.
    assert entry.token_count_note == "estimated: one token per character"


def test_a_run_that_embedded_nothing_writes_no_entry(tmp_path):
    ledger = JsonLinesLedger(tmp_path / "ledger.jsonl")
    run_entries: list[LedgerEntry] = []

    entry = AccountedEmbedder(FakeEmbedder(), new_run_id()).write_ledger_entry(
        run_entries=run_entries, ledger=ledger
    )

    assert entry is None
    assert run_entries == []
    assert not ledger.path.exists()


def test_a_failed_embedding_is_raised_unchanged_and_written_as_failed(tmp_path):
    ledger = JsonLinesLedger(tmp_path / "ledger.jsonl")
    embedder = AccountedEmbedder(FailingEmbedder(), new_run_id())

    with pytest.raises(EmbeddingServiceError, match="HTTP 503"):
        embedder.embed(["abc"])
    entry = embedder.write_ledger_entry(run_entries=[], ledger=ledger)

    assert entry is not None
    assert not entry.ok
    assert entry.error_type == "EmbeddingServiceError"
    assert entry.text_count == 0


def test_a_lost_ledger_write_is_logged_and_the_run_keeps_its_entry(caplog):
    run_entries: list[LedgerEntry] = []
    embedder = AccountedEmbedder(FakeEmbedder(), new_run_id())
    embedder.embed(["abc"])

    with caplog.at_level(logging.ERROR):
        entry = embedder.write_ledger_entry(run_entries=run_entries, ledger=BrokenLedger())

    assert run_entries == [entry]
    assert "lost ledger line" in caplog.text


def test_the_wrapper_keeps_the_model_of_the_embedder():
    inner = FakeEmbedder(vector_size=4, model_name="some-model", model_revision="r1")
    embedder = AccountedEmbedder(inner, new_run_id())

    assert (embedder.model_name, embedder.model_revision, embedder.vector_size) == (
        "some-model",
        "r1",
        4,
    )
    assert embedder.embed(["abc"]) == inner.embed(["abc"])


def test_closing_the_wrapper_leaves_the_shared_embedder_open():
    class ClosableEmbedder(FakeEmbedder):
        is_closed = False

        def close(self) -> None:
            self.is_closed = True

    shared_embedder = ClosableEmbedder()
    AccountedEmbedder(shared_embedder, new_run_id()).close()

    assert not shared_embedder.is_closed
    # The next run wraps the same embedder and can still embed.
    assert AccountedEmbedder(shared_embedder, new_run_id()).embed(["abc"])


def test_the_same_texts_give_the_same_input_hash_and_their_order_matters():
    def hash_of(*calls: list[str]) -> str:
        embedder = AccountedEmbedder(FakeEmbedder(), new_run_id())
        for texts in calls:
            embedder.embed(texts)
        return embedder.make_ledger_entry().input_hash

    assert hash_of(["ab", "c"]) == hash_of(["ab"], ["c"])
    assert hash_of(["ab", "c"]) != hash_of(["a", "bc"])


def test_a_line_written_before_embeddings_were_counted_is_an_llm_call(tmp_path):
    ledger_path = tmp_path / "ledger.jsonl"
    old_line = (
        '{"timestamp": "2026-11-01T10:00:00+00:00", "run_id": "' + "a" * 32 + '", '
        '"tenant_id": "local", "provider": "groq", "model": "m", "model_version": null, '
        '"prompt_name": "check_pr", "prompt_version": "v2", "input_hash": "' + "b" * 64 + '", '
        '"input_tokens": 10, "output_tokens": 2, "cache_read_input_tokens": null, '
        '"cache_write_input_tokens": null, "duration_ms": 5, "cost_usd": null, '
        '"stop_reason": "stop", "ok": true, "error_type": null}\n'
    )
    ledger_path.write_text(old_line, encoding="utf-8")

    [entry] = read_ledger(ledger_path)

    assert (entry.call_kind, entry.text_count, entry.token_count_note) == ("llm", None, None)


def test_the_totals_keep_embeddings_apart_from_llm_calls(tmp_path):
    ledger = JsonLinesLedger(tmp_path / "ledger.jsonl")
    embedder = AccountedEmbedder(FakeCloudEmbedder(), new_run_id())
    embedder.embed(["abc"])
    embedding_entry = embedder.write_ledger_entry(run_entries=[], ledger=ledger)
    assert embedding_entry is not None
    # An LLM call of the same provider.
    llm_entry = embedding_entry.model_copy(
        update={"call_kind": "llm", "model": "@cf/openai/gpt-oss-120b", "text_count": None}
    )
    ledger.append_entry(llm_entry)

    totals_by_model = ledger.sum_by_model("local")

    assert list(totals_by_model) == [
        ("embedding", "cloudflare", "cloudflare:@cf/baai/bge-m3"),
        ("llm", "cloudflare", "@cf/openai/gpt-oss-120b"),
    ]
    lines = [format_ledger_line(*key, totals) for key, totals in totals_by_model.items()]
    assert lines[0].startswith("embeddings | cloudflare | cloudflare:@cf/baai/bge-m3 | 1 calls")
    assert lines[1].startswith("cloudflare | @cf/openai/gpt-oss-120b | 1 calls")
    assert choose_entries_of_kind([embedding_entry, llm_entry], "embedding") == [embedding_entry]
    assert sum_entries_by_model([llm_entry]) == {
        ("llm", "cloudflare", "@cf/openai/gpt-oss-120b"): totals_by_model[
            ("llm", "cloudflare", "@cf/openai/gpt-oss-120b")
        ]
    }


def test_the_run_summary_says_when_the_local_model_counted_no_tokens():
    embedder = AccountedEmbedder(FakeEmbedder(), new_run_id())
    embedder.embed(["abc"])

    line = format_embedding_summary([embedder.make_ledger_entry()])

    assert line.startswith("embeddings (local/fake-embedding-model): tokens not counted, ")
    assert line.endswith("cost $0.0000")


def test_the_run_summary_gives_counted_tokens_and_marks_an_estimate():
    counted = AccountedEmbedder(FakeCloudEmbedder(), new_run_id())
    counted.embed(["abcd"])
    estimated = AccountedEmbedder(FakeCloudEmbedder("estimated: one token per character"), "1" * 32)
    estimated.embed(["abcd"])

    counted_line = format_embedding_summary([counted.make_ledger_entry()])
    estimated_line = format_embedding_summary([estimated.make_ledger_entry()])

    assert counted_line.startswith(
        "embeddings (cloudflare/cloudflare:@cf/baai/bge-m3): 4 in tokens, "
    )
    assert counted_line.endswith("cost n/a (free provider)")
    assert "4 in tokens (estimated), " in estimated_line


class HalfCountingEmbedder(FakeEmbedder):
    """Counts tokens on one of its calls only, like a provider that reports them now and then."""

    def __init__(self, counted_call_number: int) -> None:
        super().__init__()
        self.counted_call_number = counted_call_number
        self.call_number = 0

    def embed_and_count(self, texts: Sequence[str]) -> EmbeddedTexts:
        self.call_number += 1
        if self.call_number == self.counted_call_number:
            input_tokens: int | None = 10
        else:
            input_tokens = None
        usage = EmbeddingUsage(text_count=len(texts), input_tokens=input_tokens)
        return EmbeddedTexts(vectors=self.embed(texts), usage=usage)


@pytest.mark.parametrize("counted_call_number", [1, 2])
def test_one_call_without_a_token_count_makes_the_run_count_unknown(counted_call_number):
    embedder = AccountedEmbedder(HalfCountingEmbedder(counted_call_number), new_run_id())

    embedder.embed(["a"])
    embedder.embed(["b"])

    entry = embedder.make_ledger_entry()
    # Never 10: a count that misses a call would make the run look cheaper than it was.
    assert entry.input_tokens is None
    assert entry.text_count == 2


def test_summarize_embedding_costs_is_empty_without_embeddings_and_names_the_embedder():
    embedder = AccountedEmbedder(FakeEmbedder(), new_run_id())
    embedder.embed(["abc"])
    embedding_entry = embedder.make_ledger_entry()
    llm_entry = embedding_entry.model_copy(update={"call_kind": "llm", "cost_usd": 0.5})

    assert summarize_embedding_costs([llm_entry]) == []
    assert summarize_embedding_costs([llm_entry, embedding_entry]) == [
        EmbeddingCost(provider="local", model="fake-embedding-model", cost_usd=0.0)
    ]


def test_summarize_embedding_costs_keeps_two_models_of_one_run_apart():
    # A new PRD version embedded with the section model and an over-cap PR searched with a paid
    # model in the same run: the paid cost must not be shown under the free model's name.
    section_entry = AccountedEmbedder(FakeEmbedder(), new_run_id()).make_ledger_entry()
    search_entry = section_entry.model_copy(
        update={"provider": "voyage", "model": "voyage-4", "cost_usd": 0.02}
    )
    second_search_entry = search_entry.model_copy(update={"cost_usd": 0.01})

    costs = summarize_embedding_costs([section_entry, search_entry, second_search_entry])

    assert [(cost.provider, cost.model) for cost in costs] == [
        ("local", "fake-embedding-model"),
        ("voyage", "voyage-4"),
    ]
    assert costs[0].cost_usd == 0.0
    assert costs[1].cost_usd == pytest.approx(0.03)
