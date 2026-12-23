"""Tests for the code retrieval run of the retrieval gate: pool, cache, setups and report."""

import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

import httpx
import numpy as np
import pytest
from numpy.typing import NDArray
from pydantic import SecretStr

from evals.metrics import compute_exact_interval
from experiments.code_retrieval import (
    CHUNKS_PER_PR,
    CacheKey,
    ChunkPool,
    LanguageScores,
    ModelSource,
    RerankSetup,
    RunResults,
    RunSettings,
    VectorCache,
    build_chunk_pool,
    build_query_set,
    collect_code_words_by_item,
    embed_with_cache,
    estimate_dollars_per_thousand_prs,
    format_chunk_texts,
    format_recall_interval,
    format_report,
    hash_text,
    is_remote_model,
    list_answer_file_indexes,
    list_rewrite_texts,
    make_cache_path,
    make_cache_variant,
    make_rewrite_client,
    open_cloudflare_model,
    open_local_model,
    parse_rerank_setup,
    read_vector_cache,
    refuse_remote_models,
    refuse_rerankers,
    run_setups,
    score_rankings,
    write_vector_cache,
)
from experiments.miss_cost import (
    SOURCE_COMMIT,
    ChunkReference,
    GateItem,
    add_diff_files,
    chunk_repository_at_commit,
    has_commit,
    read_gate_items,
)
from experiments.query_rewrite import QueryRewrite, RewriteResults
from experiments.retrieval_models import InstructedQueryEmbedder, RerankScores
from experiments.retrieval_search import CodeWords, summarize_places
from prdrift.adapters.retrieval.cloudflare_embedder import (
    CLOUDFLARE_MODEL_NAME,
    QWEN3_CLOUDFLARE_MODEL_NAME,
    QWEN3_ON_CLOUDFLARE,
    CloudflareModel,
)
from prdrift.adapters.retrieval.sentence_transformers_embedder import TextEncoder
from prdrift.adapters.retrieval.voyage_embedder import (
    VOYAGE_VECTOR_SIZE,
    RequestPacer,
    VoyageEmbedder,
)
from prdrift.application.embedder import Embedder, TextRole
from prdrift.application.llm_client import LLMClient
from prdrift.domain.code_chunks import CodeChunk
from tests.fakes import FakeLLMClient


def make_chunk(path: str, symbol: str | None, text: str, start_line: int = 1) -> CodeChunk:
    return CodeChunk(
        path=path,
        symbol_name=symbol,
        kind="function",
        start_line=start_line,
        end_line=start_line + 1,
        text=text,
    )


def make_item(
    item_id: str,
    parts: Sequence[ChunkReference],
    is_negative: bool = False,
    texts: dict[str, str] | None = None,
) -> GateItem:
    return GateItem(
        item_id=item_id,
        is_negative=is_negative,
        path=parts[0].path if parts else "src/home.py",
        parts=tuple(parts),
        texts=texts or {"en": f"text of {item_id}", "he": f"hebrew text of {item_id}"},
    )


def make_pool(texts: Sequence[str], part_indexes: dict[str, list[int]]) -> ChunkPool:
    return ChunkPool(
        texts=list(texts),
        labels=[f"label {index}" for index in range(len(texts))],
        paths=[f"src/file{index}.py" for index in range(len(texts))],
        symbols=[f"symbol{index}" for index in range(len(texts))],
        part_indexes=part_indexes,
    )


class KeywordEmbedder(Embedder):
    """Gives a text the one-hot vector of the first keyword it contains; records its calls."""

    provider = "local"

    def __init__(self, keywords: Sequence[str], model_name: str = "keyword-model") -> None:
        self.keywords = list(keywords)
        self.model_name = model_name
        self.calls: list[list[str]] = []

    @property
    def model_revision(self) -> str:
        return "keyword-revision"

    @property
    def vector_size(self) -> int:
        return len(self.keywords) + 1

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        vectors = []
        for text in texts:
            vector = [0.0] * self.vector_size
            matches = [index for index, keyword in enumerate(self.keywords) if keyword in text]
            vector[matches[0] if matches else len(self.keywords)] = 1.0
            vectors.append(vector)
        return vectors


def test_pool_keeps_the_same_text_in_two_files_as_two_chunks() -> None:
    chunks_by_path = {
        "src/a.py": [make_chunk("src/a.py", "first", "def first(): pass")],
        "src/b.py": [
            make_chunk("src/b.py", "copy", "def first(): pass", start_line=10),
            make_chunk("src/b.py", "second", "def second(): pass"),
        ],
    }
    items = [
        make_item("C01", [ChunkReference("src/b.py", "second")]),
        make_item("C02", [ChunkReference("src/b.py", "copy")]),
        make_item(
            "M01", [ChunkReference("src/a.py", "first"), ChunkReference("src/b.py", "second")]
        ),
        make_item("N01", [], is_negative=True),
    ]

    pool = build_chunk_pool(chunks_by_path, items)

    assert pool.texts == ["def first(): pass", "def first(): pass", "def second(): pass"]
    assert pool.paths == ["src/a.py", "src/b.py", "src/b.py"]
    assert pool.symbols == ["first", "copy", "second"]
    assert pool.labels == ["a.py:first:1-2", "b.py:copy:10-11", "b.py:second:1-2"]
    # The copy in src/b.py points at its own chunk, not at the first file's one.
    assert pool.part_indexes == {"C01": [2], "C02": [1], "M01": [0, 2]}


def test_pool_resolves_also_contains_to_the_chunk_of_its_own_file() -> None:
    shared_text = "def tail(): pass"
    chunks_by_path = {
        "src/a.py": [make_chunk("src/a.py", "tail", shared_text, start_line=1)],
        "src/b.py": [
            make_chunk("src/b.py", "split", "def split(): start", start_line=1),
            make_chunk("src/b.py", "split", shared_text, start_line=40),
        ],
    }
    part = ChunkReference("src/b.py", "split", contains="start", also_contains=("tail",))
    items = [make_item("C01", [part])]

    pool = build_chunk_pool(chunks_by_path, items)

    assert pool.part_indexes == {"C01": [1]}
    # The second window of src/b.py, not the chunk of src/a.py with the same text.
    assert pool.alternative_indexes == {"C01": [[2]]}


def test_pool_fails_fast_when_a_part_is_not_in_the_code() -> None:
    chunks_by_path = {"src/a.py": [make_chunk("src/a.py", "first", "def first(): pass")]}

    with pytest.raises(ValueError, match="C01"):
        build_chunk_pool(chunks_by_path, [make_item("C01", [ChunkReference("src/a.py", "gone")])])


def test_header_format_names_path_and_symbol() -> None:
    pool = ChunkPool(
        texts=["x = 1", "def run(): pass"],
        labels=["a", "b"],
        paths=["src/a.py", "src/b.py"],
        symbols=[None, "run"],
        part_indexes={},
    )

    assert format_chunk_texts(pool, "raw") == ["x = 1", "def run(): pass"]
    assert format_chunk_texts(pool, "header") == [
        "src/a.py :: top level\nx = 1",
        "src/b.py :: run\ndef run(): pass",
    ]
    with pytest.raises(ValueError, match="unknown text format"):
        format_chunk_texts(pool, "fancy")


def test_second_run_with_the_same_inputs_calls_no_model(tmp_path: Path) -> None:
    embedder = KeywordEmbedder(["alpha", "beta"])
    key = CacheKey("keyword-model", "rev1", "chunks-raw")

    first = embed_with_cache(["alpha code", "beta code", "alpha code"], embedder, key, tmp_path)
    second = embed_with_cache(["alpha code", "beta code"], embedder, key, tmp_path)

    # The repeated text is embedded once; the second run reads everything from the cache.
    assert embedder.calls == [["alpha code", "beta code"]]
    assert first.newly_embedded_count == 2
    assert second.newly_embedded_count == 0
    assert second.vectors == first.vectors[:2]
    assert second.seconds_per_text is not None


def test_only_new_texts_are_embedded(tmp_path: Path) -> None:
    embedder = KeywordEmbedder(["alpha", "beta"])
    key = CacheKey("keyword-model", "rev1", "chunks-raw")
    embed_with_cache(["alpha code"], embedder, key, tmp_path)

    embed_with_cache(["alpha code", "beta code"], embedder, key, tmp_path)

    assert embedder.calls == [["alpha code"], ["beta code"]]


@pytest.mark.parametrize(
    "other_key",
    [
        CacheKey("other-model", "rev1", "chunks-raw"),
        CacheKey("keyword-model", "rev2", "chunks-raw"),
        CacheKey("keyword-model", "rev1", "chunks-header"),
    ],
)
def test_a_cache_of_another_model_revision_or_format_is_never_reused(
    tmp_path: Path, other_key: CacheKey
) -> None:
    key = CacheKey("keyword-model", "rev1", "chunks-raw")
    embed_with_cache(["alpha code"], KeywordEmbedder(["alpha"]), key, tmp_path)
    embedder = KeywordEmbedder(["alpha"])

    result = embed_with_cache(["alpha code"], embedder, other_key, tmp_path)

    assert embedder.calls == [["alpha code"]]
    assert result.newly_embedded_count == 1


def test_a_renamed_cache_file_of_another_key_is_ignored(tmp_path: Path) -> None:
    key = CacheKey("keyword-model", "rev1", "chunks-raw")
    other_key = CacheKey("keyword-model", "rev1", "chunks-header")
    embed_with_cache(["alpha code"], KeywordEmbedder(["alpha"]), key, tmp_path)
    make_cache_path(tmp_path, key).rename(make_cache_path(tmp_path, other_key))

    cache = read_vector_cache(tmp_path, other_key)

    assert cache.vectors_by_hash == {}


def test_cache_file_names_are_safe() -> None:
    path = make_cache_path(
        Path("cache"), CacheKey("cloudflare:@cf/baai/bge-m3", "abc", "chunks-raw")
    )

    assert path.name == "cloudflare_cf_baai_bge-m3__abc__chunks-raw.npz"


def test_rankings_give_places_and_multi_chunk_shares() -> None:
    items = [
        make_item("C01", [ChunkReference("a", "one")]),
        make_item("C02", [ChunkReference("a", "two")]),
        make_item("M01", [ChunkReference("a", "x"), ChunkReference("a", "y")]),
    ]
    pool = make_pool([f"t{index}" for index in range(8)], {"C01": [0], "C02": [7], "M01": [1, 6]})
    rankings = [
        [0, 1, 2, 3, 4, 5, 6, 7],
        [0, 1, 2, 3, 4, 5, 7, 6],
        [1, 0, 2, 3, 4, 5, 6, 7],
    ]

    scores = score_rankings(items, pool, rankings)

    assert scores.single_places == {"C01": 1, "C02": 7}
    assert scores.single.recall_at[5] == 0.5
    assert scores.multi_count == 1
    assert scores.all_parts_share == 0.0
    assert scores.any_part_share == 1.0


def test_rankings_must_match_the_positives() -> None:
    pool = make_pool(["t"], {"C01": [0]})

    with pytest.raises(ValueError, match="1 positives but 2 rankings"):
        score_rankings([make_item("C01", [ChunkReference("a", "one")])], pool, [[0], [0]])


def test_price_is_zero_for_local_and_list_price_for_cloudflare() -> None:
    # 300 characters at 3 characters a token (the one estimate of all experiments) = 100 tokens.
    texts = ["x" * 300] * 3

    assert estimate_dollars_per_thousand_prs("BAAI/bge-m3", texts) == 0.0
    # 100 tokens a chunk x 300 chunks x 1,000 PRs = 30 M tokens at $0.012.
    assert estimate_dollars_per_thousand_prs(CLOUDFLARE_MODEL_NAME, texts) == pytest.approx(0.36)


def make_keyword_items() -> tuple[list[GateItem], ChunkPool]:
    items = [
        make_item(
            "C01",
            [ChunkReference("src/a.py", "alpha")],
            texts={"en": "alpha please", "he": "alpha please"},
        ),
        make_item("N01", [], is_negative=True),
    ]
    pool = ChunkPool(
        texts=["def beta(): pass", "def alpha(): pass"],
        labels=["beta", "alpha"],
        paths=["src/b.py", "src/a.py"],
        symbols=["beta", "alpha"],
        part_indexes={"C01": [1]},
    )
    return items, pool


def test_every_format_and_language_gets_a_row(tmp_path: Path) -> None:
    items, pool = make_keyword_items()

    def open_model(model_name: str) -> ModelSource:
        embedder = KeywordEmbedder(["alpha", "beta"], model_name)
        return ModelSource(model_name, "rev", embedder, embedder, is_remote=False)

    settings = RunSettings(["raw", "header"], cache_dir=tmp_path)

    results = run_setups(["keyword-model"], items, pool, settings, open_model=open_model)

    setups = {(row.text_format, row.method, row.language) for row in results.rows}
    assert setups == {
        ("raw", "dense", "en"),
        ("raw", "dense", "he"),
        ("header", "dense", "en"),
        ("header", "dense", "he"),
    }
    assert all(row.scores.single_places == {"C01": 1} for row in results.rows)
    assert results.errors == {}


def test_a_failing_model_is_named_and_the_next_one_runs(tmp_path: Path) -> None:
    items, pool = make_keyword_items()

    def open_model(model_name: str) -> ModelSource:
        if model_name == "broken":
            raise OSError("no network\nsecond line")
        embedder = KeywordEmbedder(["alpha"], model_name)
        return ModelSource(model_name, "rev", embedder, embedder, is_remote=True)

    settings = RunSettings(["raw"], cache_dir=tmp_path)

    results = run_setups(["broken", "working"], items, pool, settings, open_model=open_model)

    assert results.errors == {"broken": "OSError: no network"}
    assert [row.model_name for row in results.rows] == ["working", "working"]
    assert all(row.is_remote for row in results.rows)


def test_report_has_costs_revisions_errors_and_misses(tmp_path: Path) -> None:
    items, pool = make_keyword_items()
    embedder = KeywordEmbedder(["beta"])
    source = ModelSource("keyword-model", "rev9", embedder, embedder, is_remote=True)
    settings = RunSettings(["raw"], cache_dir=tmp_path)
    results = run_setups(["keyword-model"], items, pool, settings, open_model=lambda _name: source)
    results.errors["bad-model"] = "OSError: no network"

    report = format_report(results, pool, "test CPU", datetime(2026, 12, 10, 12, 0, tzinfo=UTC))

    assert (
        "| keyword-model | raw | original | dense | en | 1.00 | 1.00 | 1.00 | 0.05-1.00 "
        "| 1.00 | 1 | 1 | - / - |" in report
    )
    assert "| yes |" in report
    assert "| bad-model | not measured: OSError: no network |" in report
    assert "- keyword-model: rev9" in report
    assert "- keyword-model raw original dense en: none" in report
    assert f"code of commit: {SOURCE_COMMIT}; pool: 2 chunks" in report


def test_report_header_separator_and_rows_have_the_same_columns(tmp_path: Path) -> None:
    items, pool = make_keyword_items()
    embedder = KeywordEmbedder(["beta"])
    source = ModelSource("keyword-model", "rev9", embedder, embedder, is_remote=True)
    settings = RunSettings(["raw"], cache_dir=tmp_path)
    results = run_setups(["keyword-model"], items, pool, settings, open_model=lambda _name: source)

    report = format_report(results, pool, "cpu", datetime(2026, 12, 10, tzinfo=UTC))

    table = [line for line in report.splitlines() if line.startswith(("| ", "|-"))]
    header, separator, *rows = table
    assert "| recall@5 90% |" in header
    assert {line.count("|") for line in [header, separator, *rows]} == {header.count("|")}


def test_recall_interval_counts_only_places_inside_the_top_5() -> None:
    places = {"A": 1, "B": 5, "C": 6, "D": 40}
    scores = LanguageScores(
        single=summarize_places(list(places.values())),
        single_places=places,
        multi_count=0,
        all_parts_share=None,
        any_part_share=None,
    )

    lower, upper = compute_exact_interval(2, 4)

    assert format_recall_interval(scores) == f"{lower:.2f}-{upper:.2f}"


def test_report_without_rows_still_renders() -> None:
    pool = make_pool([], {})

    report = format_report(RunResults(), pool, "cpu", datetime(2026, 12, 10, tzinfo=UTC))

    assert "## Model revisions" in report


def test_cached_vectors_are_plain_float_lists(tmp_path: Path) -> None:
    key = CacheKey("keyword-model", "rev1", "chunks-raw")
    embed_with_cache(["alpha"], KeywordEmbedder(["alpha"]), key, tmp_path)

    with np.load(make_cache_path(tmp_path, key)) as stored:
        assert stored["vectors"].shape == (1, 2)
        assert str(stored["kind"]) == "chunks-raw"


class FailingAfterEmbedder(KeywordEmbedder):
    """Embeds the first texts it is given, then fails like a stopped run."""

    def __init__(self, keywords: list[str], texts_before_failure: int) -> None:
        super().__init__(keywords)
        self.texts_left = texts_before_failure

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if len(texts) > self.texts_left:
            raise RuntimeError("stopped")
        self.texts_left -= len(texts)
        return super().embed(texts)


def test_a_stopped_run_keeps_the_parts_already_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("experiments.code_retrieval.SAVE_EVERY_TEXTS", 2)
    key = CacheKey("keyword-model", "rev1", "chunks-raw")
    texts = ["alpha one", "beta two", "alpha three", "beta four", "alpha five"]

    with pytest.raises(RuntimeError, match="stopped"):
        embed_with_cache(texts, FailingAfterEmbedder(["alpha", "beta"], 4), key, tmp_path)

    cache = read_vector_cache(tmp_path, key)
    assert set(cache.vectors_by_hash) == {hash_text(text) for text in texts[:4]}
    assert cache.embedded_count == 4

    # The rerun embeds only the one text that was never saved.
    rerun_embedder = KeywordEmbedder(["alpha", "beta"])
    embedded = embed_with_cache(texts, rerun_embedder, key, tmp_path)
    assert embedded.newly_embedded_count == 1
    assert len(embedded.vectors) == 5


def test_rate_limit_waits_are_left_out_of_the_measured_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    def answer(request: httpx.Request) -> httpx.Response:
        now[0] += 2.0  # every request takes 2 seconds
        count = len(json.loads(request.content)["input"])
        vector = [1.0] + [0.0] * (VOYAGE_VECTOR_SIZE - 1)
        rows = [{"index": index, "embedding": vector} for index in range(count)]
        return httpx.Response(200, json={"data": rows})

    monkeypatch.setattr("experiments.code_retrieval.time.perf_counter", lambda: now[0])
    pacer = RequestPacer(21.0, clock=lambda: now[0], sleep=sleep)
    embedder = VoyageEmbedder(
        SecretStr("key"),
        "voyage:voyage-4",
        "passage",
        client=httpx.Client(transport=httpx.MockTransport(answer)),
        pacer=pacer,
    )
    # Two batches of 32 texts: the second one waits 19 seconds for its turn.
    texts = [f"text {index}" for index in range(33)]

    embed_with_cache(texts, embedder, CacheKey("voyage:voyage-4", "v", "chunks-raw"), tmp_path)

    assert pacer.waited_seconds == 19.0
    cache = read_vector_cache(tmp_path, CacheKey("voyage:voyage-4", "v", "chunks-raw"))
    assert cache.embedded_seconds == 4.0


def test_seconds_per_pr_come_from_the_time_stored_with_the_vectors(tmp_path: Path) -> None:
    items, pool = make_keyword_items()
    embedder = KeywordEmbedder(["alpha", "beta"])
    chunk_texts = format_chunk_texts(pool, "raw")
    # Two chunk texts that took 3 seconds in all: 1.5 seconds a text.
    write_vector_cache(
        tmp_path,
        VectorCache(
            CacheKey("keyword-model", "rev", "chunks-raw"),
            vectors_by_hash={
                hash_text(text): vector
                for text, vector in zip(chunk_texts, embedder.embed(chunk_texts), strict=True)
            },
            embedded_seconds=3.0,
            embedded_count=2,
        ),
    )
    source = ModelSource("keyword-model", "rev", embedder, embedder, is_remote=False)

    settings = RunSettings(["raw"], cache_dir=tmp_path)

    results = run_setups(["keyword-model"], items, pool, settings, open_model=lambda _name: source)

    assert all(row.seconds_per_pr == 1.5 * CHUNKS_PER_PR for row in results.rows)


class OnesEncoder(TextEncoder):
    """A loaded model stand-in: one-vectors of size 3."""

    def encode(
        self,
        inputs: Sequence[str],
        *,
        normalize_embeddings: bool,
        convert_to_numpy: bool,
        show_progress_bar: bool,
    ) -> NDArray[np.float32]:
        return np.ones((len(inputs), 3), dtype=np.float32)

    def get_embedding_dimension(self) -> int | None:
        return 3


def test_a_fully_cached_run_never_loads_the_local_model(tmp_path: Path) -> None:
    loads: list[str] = []

    def load_model(model_name: str) -> TextEncoder:
        loads.append(model_name)
        return OnesEncoder()

    def open_source() -> ModelSource:
        return open_local_model(
            "local-model",
            download=lambda _name: None,
            load_model=load_model,
            describe_model=lambda _name: ("rev", 1.0),
        )

    key = CacheKey("local-model", "rev", "chunks-raw")
    first = open_source()
    embed_with_cache(["alpha", "beta"], first.passage_embedder, key, tmp_path)
    embed_with_cache(["gamma"], first.query_embedder, CacheKey("local-model", "rev", "q"), tmp_path)
    assert loads == ["local-model"]

    second = open_source()
    embed_with_cache(["alpha", "beta"], second.passage_embedder, key, tmp_path)

    # Both roles of the first source shared one load; the cached rerun loaded nothing.
    assert loads == ["local-model"]


@pytest.mark.skipif(not has_commit(SOURCE_COMMIT), reason="shallow clone without SOURCE_COMMIT")
def test_every_positive_of_the_pairs_file_is_in_the_pool() -> None:
    items = read_gate_items()
    chunks_by_path = add_diff_files(chunk_repository_at_commit(SOURCE_COMMIT), items)

    pool = build_chunk_pool(chunks_by_path, items)

    positives = [item for item in items if not item.is_negative]
    assert set(pool.part_indexes) == {item.item_id for item in positives}
    for item in positives:
        assert len(pool.part_indexes[item.item_id]) == len(item.parts)


def make_rewrites() -> RewriteResults:
    return RewriteResults(
        rewrites={
            "alpha please": QueryRewrite(english_text="alpha please", keywords=["alpha"]),
            "hebrew alpha": QueryRewrite(english_text="alpha in English", keywords=["alpha"]),
        },
        failures={"hebrew beta": "LLMProviderError: server error"},
    )


def make_two_language_items() -> list[GateItem]:
    return [
        make_item(
            "C01",
            [ChunkReference("src/a.py", "alpha")],
            texts={"en": "alpha please", "he": "hebrew alpha"},
        ),
        make_item(
            "C02",
            [ChunkReference("src/b.py", "beta")],
            texts={"en": "beta please", "he": "hebrew beta"},
        ),
    ]


def test_english_variant_keeps_english_and_uses_the_translation_otherwise() -> None:
    items = make_two_language_items()

    english = build_query_set(items, "en", "english", make_rewrites())
    hebrew = build_query_set(items, "he", "english", make_rewrites())

    assert english.texts == {"C01": "alpha please", "C02": "beta please"}
    assert english.dropped == {}
    assert hebrew.texts == {"C01": "alpha in English"}
    assert hebrew.dropped == {"C02": "LLMProviderError: server error"}


def test_keywords_variant_adds_code_names_after_the_english_text() -> None:
    items = make_two_language_items()

    english = build_query_set(items, "en", "keywords", make_rewrites())
    hebrew = build_query_set(items, "he", "keywords", make_rewrites())

    assert english.texts["C01"] == "alpha please\nalpha"
    assert english.dropped == {"C02": "no LLM rewrite was asked for"}
    assert hebrew.texts == {"C01": "alpha in English\nalpha"}


def test_rewrites_are_asked_only_for_what_the_variants_need() -> None:
    items = [*make_two_language_items(), make_item("N01", [], is_negative=True)]

    assert list_rewrite_texts(items, ["original"]) == []
    assert list_rewrite_texts(items, ["english"]) == ["hebrew alpha", "hebrew beta"]
    assert list_rewrite_texts(items, ["keywords"]) == [
        "alpha please",
        "hebrew alpha",
        "beta please",
        "hebrew beta",
    ]


def test_a_requirement_without_a_query_is_left_out_and_named(tmp_path: Path) -> None:
    items = make_two_language_items()
    pool = ChunkPool(
        texts=["def alpha(): pass", "def beta(): pass"],
        labels=["alpha", "beta"],
        paths=["src/a.py", "src/b.py"],
        symbols=["alpha", "beta"],
        part_indexes={"C01": [0], "C02": [1]},
    )
    embedder = KeywordEmbedder(["alpha", "beta"])
    source = ModelSource("keyword-model", "rev", embedder, embedder, is_remote=False)
    settings = RunSettings(["raw"], query_variants=["english"], cache_dir=tmp_path)

    results = run_setups(
        ["keyword-model"], items, pool, settings, make_rewrites(), lambda _name: source
    )
    report = format_report(results, pool, "cpu", datetime(2026, 12, 10, tzinfo=UTC))

    hebrew_row = next(row for row in results.rows if row.language == "he")
    assert hebrew_row.scores.single_places == {"C01": 1}
    assert "keyword-model raw english dense he: C02 (LLMProviderError: server error)" in report


def test_a_variant_no_requirement_has_is_noted_not_scored(tmp_path: Path) -> None:
    items, pool = make_keyword_items()
    embedder = KeywordEmbedder(["alpha"])
    source = ModelSource("keyword-model", "rev", embedder, embedder, is_remote=False)
    settings = RunSettings(["raw"], query_variants=["keywords"], cache_dir=tmp_path)

    results = run_setups(["keyword-model"], items, pool, settings, open_model=lambda _n: source)

    assert results.rows == []
    assert len(results.notes) == 2


class TopSwapReranker:
    """Gives the higher score to the candidate it is told to prefer."""

    settings = "test settings"

    def __init__(self, preferred_text: str | None) -> None:
        self.model_name = "org/swap-reranker"
        self.preferred_text = preferred_text

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        return [1.0 if document == self.preferred_text else 0.0 for document in documents]


def test_chosen_setups_get_a_reranked_row_and_unchanged_top_is_reported(tmp_path: Path) -> None:
    items, pool = make_keyword_items()
    embedder = KeywordEmbedder(["alpha", "beta"])
    source = ModelSource("keyword-model", "rev", embedder, embedder, is_remote=False)
    settings = RunSettings(
        ["raw"],
        rerank_scores=[
            RerankScores(TopSwapReranker(None), directory=tmp_path, clock=make_ticking_clock())
        ],
        rerank_setups=[RerankSetup("keyword-model", "raw", "original")],
        cache_dir=tmp_path,
    )

    results = run_setups(["keyword-model"], items, pool, settings, open_model=lambda _n: source)
    report = format_report(results, pool, "cpu", datetime(2026, 12, 10, tzinfo=UTC))

    methods = [row.method for row in results.rows if row.language == "en"]
    assert methods == ["dense", "dense+swap-reranker"]
    reranked = next(row for row in results.rows if row.method == "dense+swap-reranker")
    assert reranked.changed_top_count == 0
    assert "top 5 unchanged for every query" in report
    # Every scoring call takes 1 tick; a query's pairs share it, so a top of 30 costs 30 / n ticks
    # per pair: the reported time is per requirement, not per pair.
    assert reranked.rerank_seconds_per_query is not None
    assert "s per requirement (30 chunks)" in report


def test_a_setup_that_was_not_chosen_is_never_reranked(tmp_path: Path) -> None:
    items, pool = make_keyword_items()
    embedder = KeywordEmbedder(["alpha", "beta"])
    source = ModelSource("keyword-model", "rev", embedder, embedder, is_remote=False)
    settings = RunSettings(
        ["raw", "header"],
        rerank_scores=[RerankScores(TopSwapReranker(None), directory=tmp_path)],
        rerank_setups=[RerankSetup("keyword-model", "header", "original")],
        cache_dir=tmp_path,
    )

    results = run_setups(["keyword-model"], items, pool, settings, open_model=lambda _n: source)

    methods = [(row.text_format, row.method) for row in results.rows if row.language == "en"]
    assert methods == [
        ("raw", "dense"),
        ("header", "dense"),
        ("header", "dense+swap-reranker"),
    ]


class CloudSwapReranker(TopSwapReranker):
    """The same fake reranker under the name of a cloud one."""

    def __init__(self) -> None:
        super().__init__(None)
        self.model_name = "voyage:rerank-3"


def test_a_cloud_reranker_marks_its_row_as_sending_code_away(tmp_path: Path) -> None:
    items, pool = make_keyword_items()
    embedder = KeywordEmbedder(["alpha", "beta"])
    source = ModelSource("keyword-model", "rev", embedder, embedder, is_remote=False)
    settings = RunSettings(
        ["raw"],
        rerank_scores=[RerankScores(CloudSwapReranker(), directory=tmp_path)],
        rerank_setups=[RerankSetup("keyword-model", "raw", "original")],
        cache_dir=tmp_path,
    )

    results = run_setups(["keyword-model"], items, pool, settings, open_model=lambda _n: source)

    leaves_by_method = {row.method: row.is_remote for row in results.rows if row.language == "en"}
    # The vectors were made on this machine, but the cloud reranker read the code.
    assert leaves_by_method == {"dense": False, "dense+voyage:rerank-3": True}


def test_a_rerank_setup_is_read_from_its_three_parts() -> None:
    setup = parse_rerank_setup("org/model,header,keywords", ["org/model"])

    assert setup == RerankSetup("org/model", "header", "keywords")


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("org/model,header,dense,keywords", "expected model,format,variant"),
        ("org/other,header,keywords", "not in --models"),
        ("org/model,footer,keywords", "unknown format"),
        ("org/model,header,quote", "unknown query variant"),
    ],
)
def test_a_wrong_rerank_setup_stops_the_run_with_its_reason(value: str, message: str) -> None:
    with pytest.raises(SystemExit, match=message):
        parse_rerank_setup(value, ["org/model"])


def test_a_local_only_run_refuses_a_reranker_and_takes_none() -> None:
    refuse_rerankers([])

    with pytest.raises(SystemExit, match="voyage:rerank-3"):
        refuse_rerankers(["voyage:rerank-3"])


def make_ticking_clock() -> Callable[[], float]:
    """Return a clock that moves 1 second at every reading."""
    ticks = [0.0]

    def read() -> float:
        ticks[0] += 1.0
        return ticks[0]

    return read


def test_reranker_time_per_requirement_comes_from_the_saved_seconds(tmp_path: Path) -> None:
    items, pool = make_keyword_items()
    embedder = KeywordEmbedder(["alpha", "beta"])
    source = ModelSource("keyword-model", "rev", embedder, embedder, is_remote=False)
    reranker = TopSwapReranker(None)

    def make_settings(scores: RerankScores) -> RunSettings:
        return RunSettings(
            ["raw"],
            rerank_scores=[scores],
            rerank_setups=[RerankSetup("keyword-model", "raw", "original")],
            cache_dir=tmp_path,
        )

    first = run_setups(
        ["keyword-model"],
        items,
        pool,
        make_settings(RerankScores(reranker, directory=tmp_path, clock=make_ticking_clock())),
        open_model=lambda _n: source,
    )
    # A rerun reads the saved scores and their seconds: the time is the same, nothing is scored.
    rerun = run_setups(
        ["keyword-model"],
        items,
        pool,
        make_settings(RerankScores(reranker, directory=tmp_path)),
        open_model=lambda _n: source,
    )

    def reranked_seconds(results: RunResults) -> list[float | None]:
        return [row.rerank_seconds_per_query for row in results.rows if "+" in row.method]

    assert reranked_seconds(first) == reranked_seconds(rerun)
    assert all(seconds is not None and seconds > 0 for seconds in reranked_seconds(first))


def test_rewrites_of_a_local_only_run_never_make_an_llm_client() -> None:
    made: list[str] = []

    def make_client(provider: str) -> LLMClient:
        made.append(provider)
        return FakeLLMClient("{}")

    assert make_rewrite_client("anthropic", True, make_client) == (None, None)
    assert made == []

    client, ledger = make_rewrite_client("anthropic", False, make_client)
    assert made == ["anthropic"]
    assert client is not None
    assert ledger is not None


def test_another_model_setting_never_reuses_vectors(tmp_path: Path) -> None:
    texts = ["alpha one"]
    float32_key = CacheKey("local-model", "rev", "chunks-raw", "float32 max 8192 tokens")
    embed_with_cache(texts, KeywordEmbedder(["alpha"]), float32_key, tmp_path)
    other_key = CacheKey("local-model", "rev", "chunks-raw", "bfloat16 max 8192 tokens")

    embedded = embed_with_cache(texts, KeywordEmbedder(["alpha"]), other_key, tmp_path)

    assert embedded.newly_embedded_count == 1
    assert make_cache_path(tmp_path, float32_key) != make_cache_path(tmp_path, other_key)


def test_a_cache_file_without_settings_is_read_as_an_api_model_file(tmp_path: Path) -> None:
    key = CacheKey("voyage:voyage-4", "voyage-4", "chunks-raw")
    np.savez(
        make_cache_path(tmp_path, key),
        model_name=np.array(key.model_name),
        revision=np.array(key.revision),
        kind=np.array(key.kind),
        hashes=np.array([hash_text("alpha")]),
        vectors=np.array([[1.0, 0.0]]),
        embedded_seconds=np.array(2.0),
        embedded_count=np.array(1),
    )

    cache = read_vector_cache(tmp_path, key)

    assert cache.vectors_by_hash == {hash_text("alpha"): [1.0, 0.0]}


def test_a_write_cut_in_the_middle_leaves_the_old_cache_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = CacheKey("keyword-model", "rev1", "chunks-raw")
    embed_with_cache(["alpha"], KeywordEmbedder(["alpha"]), key, tmp_path)

    def write_half_and_stop(path: Path, **_arrays: object) -> None:
        Path(path).write_bytes(b"PK broken")
        raise KeyboardInterrupt

    monkeypatch.setattr("experiments.code_retrieval.np.savez", write_half_and_stop)
    with pytest.raises(KeyboardInterrupt):
        embed_with_cache(["alpha", "beta"], KeywordEmbedder(["alpha"]), key, tmp_path)
    monkeypatch.undo()

    assert set(read_vector_cache(tmp_path, key).vectors_by_hash) == {hash_text("alpha")}


def test_remote_models_are_named_and_refused_in_a_local_only_run() -> None:
    assert is_remote_model(CLOUDFLARE_MODEL_NAME)
    assert is_remote_model(QWEN3_CLOUDFLARE_MODEL_NAME)
    assert is_remote_model("voyage:voyage-code-4")
    assert not is_remote_model("BAAI/bge-m3")
    refuse_remote_models(["BAAI/bge-m3", "Qwen/Qwen3-Embedding-0.6B"])
    with pytest.raises(SystemExit, match="voyage:voyage-4"):
        refuse_remote_models(["BAAI/bge-m3", "voyage:voyage-4"])


def test_a_voyage_error_stops_only_that_model(tmp_path: Path) -> None:
    items, pool = make_keyword_items()

    def open_model(model_name: str) -> ModelSource:
        if model_name.startswith("voyage:"):
            client = httpx.Client(
                transport=httpx.MockTransport(
                    lambda _request: httpx.Response(500, text="server error")
                )
            )
            pacer = RequestPacer(0.0, sleep=lambda _seconds: None)
            voyage = VoyageEmbedder(
                SecretStr("key"), model_name, "passage", client=client, pacer=pacer
            )
            return ModelSource(model_name, "voyage-4", voyage, voyage, is_remote=True)
        embedder = KeywordEmbedder(["alpha"], model_name)
        return ModelSource(model_name, "rev", embedder, embedder, is_remote=False)

    settings = RunSettings(["raw"], cache_dir=tmp_path)
    results = run_setups(
        ["voyage:voyage-4", "keyword-model"], items, pool, settings, open_model=open_model
    )

    assert results.errors == {
        "voyage:voyage-4": "EmbeddingServiceError: Voyage AI is busy or down (HTTP 500); "
        "try again later"
    }
    assert {row.model_name for row in results.rows} == {"keyword-model"}


def test_a_query_task_line_gets_its_own_cache_kind() -> None:
    def load_model(_name: str) -> TextEncoder:
        return OnesEncoder()

    source = open_local_model(
        "Qwen/Qwen3-Embedding-0.6B",
        download=lambda _name: None,
        load_model=load_model,
        describe_model=lambda _name: ("rev", 1.0),
    )
    plain = open_local_model(
        "BAAI/bge-m3",
        download=lambda _name: None,
        load_model=load_model,
        describe_model=lambda _name: ("rev", 1.0),
    )

    assert source.query_kind_suffix.startswith("-instructed-")
    assert isinstance(source.query_embedder, InstructedQueryEmbedder)
    assert plain.query_kind_suffix == ""


def make_filter_rewrites() -> RewriteResults:
    return RewriteResults(
        rewrites={
            "alpha please": QueryRewrite(
                english_text="alpha please", keywords=["readSnapshot", "snapshot_remover"]
            ),
            "beta please": QueryRewrite(english_text="beta please", keywords=["fence_remover"]),
        }
    )


def make_filter_code_words() -> dict[str, CodeWords]:
    code_words = CodeWords(
        words=frozenset({"read", "snapshot", "fence"}), generic_words=frozenset({"read"})
    )
    return {"C01": code_words, "C02": code_words}


def test_filtered_keywords_keep_only_names_in_the_code_and_count_them() -> None:
    items = make_two_language_items()

    query_set = build_query_set(
        items, "en", "keywords-in-codebase", make_filter_rewrites(), make_filter_code_words()
    )

    assert query_set.texts["C01"] == "alpha please\nreadSnapshot"
    assert query_set.keyword_count == 3
    assert query_set.kept_keyword_count == 1
    assert query_set.queries_without_keywords == 1


def test_a_query_without_keywords_after_the_filter_is_the_english_text_alone() -> None:
    items = make_two_language_items()

    query_set = build_query_set(
        items, "en", "keywords-in-files", make_filter_rewrites(), make_filter_code_words()
    )

    assert query_set.texts["C02"] == "beta please"


def test_the_unfiltered_keywords_variant_is_unchanged_by_the_filter() -> None:
    items = make_two_language_items()

    query_set = build_query_set(items, "en", "keywords", make_filter_rewrites())

    assert query_set.texts["C02"] == "beta please\nfence_remover"


def test_a_filtered_variant_without_code_words_stops_at_once() -> None:
    with pytest.raises(ValueError, match="code words"):
        build_query_set(make_two_language_items(), "en", "keywords-in-codebase", make_rewrites())


def test_filtered_variants_need_the_keyword_rewrites() -> None:
    items = make_two_language_items()

    assert list_rewrite_texts(items, ["keywords-in-files"]) == list_rewrite_texts(
        items, ["keywords"]
    )


def test_filtered_variants_read_and_write_the_vectors_of_the_keywords_variant() -> None:
    assert make_cache_variant("keywords-in-codebase") == "keywords"
    assert make_cache_variant("keywords-in-files") == "keywords"
    assert make_cache_variant("english") == "english"


def make_two_codebase_pool() -> ChunkPool:
    # Two codebases with a file of the same name; the item's right chunk is chunk 0 in "one".
    return ChunkPool(
        texts=[
            "def read_snapshot(): pass",
            "def write_snapshot(): pass",
            "def strip_fence(): pass",
            "def read_ledger(): pass",
            "def read_prompt(): pass",
        ],
        labels=[f"label {index}" for index in range(5)],
        paths=["src/a.py", "src/a.py", "src/b.py", "src/a.py", "src/c.py"],
        symbols=[None] * 5,
        part_indexes={"C01": [0]},
        codebase_by_item={"C01": "one"},
        indexes_by_codebase={"one": [0, 1, 2, 4], "two": [3]},
    )


def test_the_pr_simulation_takes_the_files_of_the_right_chunks_in_their_codebase() -> None:
    pool = make_two_codebase_pool()

    assert list_answer_file_indexes(pool, "C01") == [0, 1]


def test_files_are_compared_but_generic_words_come_from_the_whole_codebase() -> None:
    pool = make_two_codebase_pool()
    items = [make_item("C01", [ChunkReference("src/a.py", "read_snapshot")])]

    in_files = collect_code_words_by_item(items, pool, pool.texts, "keywords-in-files")
    in_codebase = collect_code_words_by_item(items, pool, pool.texts, "keywords-in-codebase")

    # "fence" lives in b.py, outside the right file; "ledger" in the other codebase.
    assert "fence" not in in_files["C01"].words
    assert "fence" in in_codebase["C01"].words
    assert "ledger" not in in_codebase["C01"].words
    # "snapshot" is in 2 of the 4 chunks of codebase "one" (50%): generic, though both are in a.py.
    assert in_files["C01"].generic_words == in_codebase["C01"].generic_words
    assert "snapshot" in in_files["C01"].generic_words


def test_qwen3_on_cloudflare_gets_one_embedder_per_role() -> None:
    made: list[tuple[str, str]] = []

    def make_embedder(model: CloudflareModel, text_role: TextRole) -> Embedder:
        made.append((model.model_id, text_role))
        return KeywordEmbedder(["alpha"], model_name=model.model_name)

    source = open_cloudflare_model(QWEN3_ON_CLOUDFLARE, make_embedder)

    assert source.model_name == QWEN3_CLOUDFLARE_MODEL_NAME
    assert source.is_remote
    assert made == [
        ("@cf/qwen/qwen3-embedding-0.6b", "passage"),
        ("@cf/qwen/qwen3-embedding-0.6b", "query"),
    ]


def test_a_filtered_run_reuses_keyword_vectors_and_notes_the_kept_keywords(
    tmp_path: Path,
) -> None:
    items = make_two_language_items()
    filler_texts = [f"def filler_{name}(): pass" for name in ("one", "two", "three", "four")]
    pool = ChunkPool(
        texts=["def alpha_read_snapshot(): pass", "def beta_strip_fence(): pass", *filler_texts],
        labels=[f"label {index}" for index in range(6)],
        paths=["src/a.py", "src/b.py", *["src/c.py"] * 4],
        symbols=[None] * 6,
        part_indexes={"C01": [0], "C02": [1]},
    )
    rewrites = RewriteResults(
        rewrites={
            "alpha please": QueryRewrite(
                english_text="alpha please", keywords=["readSnapshot", "snapshot_remover"]
            ),
            "beta please": QueryRewrite(english_text="beta please", keywords=["strip_fence"]),
        }
    )
    embedder = KeywordEmbedder(["alpha", "beta"])
    source = ModelSource("keyword-model", "rev", embedder, embedder, is_remote=False)

    def run(variant: str) -> RunResults:
        settings = RunSettings(["raw"], query_variants=[variant], cache_dir=tmp_path)
        return run_setups(["keyword-model"], items, pool, settings, rewrites, lambda _name: source)

    run("keywords")
    embedder.calls.clear()
    results = run("keywords-in-codebase")

    # C02 kept its only keyword, so its query is unchanged and its vector comes from the cache.
    assert embedder.calls == [["alpha please\nreadSnapshot"]]
    assert not list(tmp_path.glob("*keywords-in-codebase*"))
    assert (
        "keyword-model raw keywords-in-codebase en: kept 2 of 3 keywords; 0 queries have none left"
        in results.notes
    )
    english_row = next(row for row in results.rows if row.language == "en")
    assert english_row.scores.single_places == {"C01": 1, "C02": 1}
