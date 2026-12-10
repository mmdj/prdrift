"""Tests for the code retrieval run of the retrieval gate: pool, cache, setups and report."""

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from experiments.code_retrieval import (
    BM25_MODEL_NAME,
    CHUNKS_PER_PR,
    CacheKey,
    ChunkPool,
    ModelSource,
    RunResults,
    VectorCache,
    build_chunk_pool,
    embed_with_cache,
    estimate_dollars_per_thousand_prs,
    format_chunk_texts,
    format_report,
    hash_text,
    make_cache_path,
    open_local_model,
    read_vector_cache,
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
from prdrift.adapters.retrieval.cloudflare_embedder import CLOUDFLARE_MODEL_NAME
from prdrift.adapters.retrieval.sentence_transformers_embedder import TextEncoder
from prdrift.application.embedder import Embedder
from prdrift.domain.code_chunks import CodeChunk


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


def test_pool_holds_each_text_once_with_its_first_file() -> None:
    chunks_by_path = {
        "src/a.py": [make_chunk("src/a.py", "first", "def first(): pass")],
        "src/b.py": [
            make_chunk("src/b.py", "copy", "def first(): pass", start_line=10),
            make_chunk("src/b.py", "second", "def second(): pass"),
        ],
    }
    items = [
        make_item("C01", [ChunkReference("src/b.py", "second")]),
        make_item(
            "M01", [ChunkReference("src/a.py", "first"), ChunkReference("src/b.py", "second")]
        ),
        make_item("N01", [], is_negative=True),
    ]

    pool = build_chunk_pool(chunks_by_path, items)

    assert pool.texts == ["def first(): pass", "def second(): pass"]
    assert pool.paths == ["src/a.py", "src/b.py"]
    assert pool.symbols == ["first", "second"]
    assert pool.part_indexes == {"C01": [1], "M01": [0, 1]}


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
    texts = ["x" * 400] * 3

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


def test_every_method_and_format_gets_a_row_and_bm25_has_no_model(tmp_path: Path) -> None:
    items, pool = make_keyword_items()

    def open_model(model_name: str) -> ModelSource:
        embedder = KeywordEmbedder(["alpha", "beta"], model_name)
        return ModelSource(model_name, "rev", embedder, embedder, is_remote=False)

    results = run_setups(
        ["keyword-model"],
        items,
        pool,
        ["raw", "header"],
        ["dense", "bm25", "hybrid", "two-step"],
        cache_dir=tmp_path,
        open_model=open_model,
    )

    setups = {(row.model_name, row.text_format, row.method, row.language) for row in results.rows}
    assert len(results.rows) == 16
    assert (BM25_MODEL_NAME, "raw", "bm25", "en") in setups
    assert ("keyword-model", "header", "two-step", "he") in setups
    assert all(row.scores.single_places == {"C01": 1} for row in results.rows)
    assert results.errors == {}


def test_a_failing_model_is_named_and_the_next_one_runs(tmp_path: Path) -> None:
    items, pool = make_keyword_items()

    def open_model(model_name: str) -> ModelSource:
        if model_name == "broken":
            raise OSError("no network\nsecond line")
        embedder = KeywordEmbedder(["alpha"], model_name)
        return ModelSource(model_name, "rev", embedder, embedder, is_remote=True)

    results = run_setups(
        ["broken", "working"], items, pool, ["raw"], ["dense"], tmp_path, open_model
    )

    assert results.errors == {"broken": "OSError: no network"}
    assert [row.model_name for row in results.rows] == ["working", "working"]
    assert all(row.is_remote for row in results.rows)


def test_report_has_costs_revisions_errors_and_misses(tmp_path: Path) -> None:
    items, pool = make_keyword_items()
    embedder = KeywordEmbedder(["beta"])
    source = ModelSource("keyword-model", "rev9", embedder, embedder, is_remote=True)
    results = run_setups(
        ["keyword-model"],
        items,
        pool,
        ["raw"],
        ["dense"],
        cache_dir=tmp_path,
        open_model=lambda _name: source,
    )
    results.errors["bad-model"] = "OSError: no network"

    report = format_report(results, pool, "test CPU", datetime(2026, 12, 10, 12, 0, tzinfo=UTC))

    assert (
        "| keyword-model | raw | dense | en | 1.00 | 1.00 | 1.00 | 1.00 | 1 | 1 | - / - |" in report
    )
    assert "| yes |" in report
    assert "| bad-model | not measured: OSError: no network |" in report
    assert "- keyword-model: rev9" in report
    assert "- keyword-model raw dense en: none" in report
    assert f"code of commit: {SOURCE_COMMIT}; pool: 2 distinct chunk texts" in report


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

    results = run_setups(
        ["keyword-model"], items, pool, ["raw"], ["dense"], tmp_path, lambda _name: source
    )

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
