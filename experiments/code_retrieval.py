"""Code retrieval recall: how well each retrieval setup finds the chunk that implements a requirement.

Run from the repo root (local models need the optional group; the first run downloads them):
    uv run --extra embeddings python -m experiments.code_retrieval
    uv run --extra embeddings --env-file .env python -m experiments.code_retrieval \
        --models BAAI/bge-m3 voyage:voyage-code-4 --variants original english keywords \
        --rerankers BAAI/bge-reranker-v2-m3 --rerank-setups BAAI/bge-m3,header,dense,english
    uv run --extra embeddings python -m experiments.code_retrieval --local-only

This is the recall run of the retrieval gate (PRD F-10; method in
experiments/retrieval_gate_method.md). It reads the pairs file of experiments/miss_cost.py and
cuts the same code: every Python file under src/prdrift as it was in commit SOURCE_COMMIT, plus the
home files that live in a diff (cases/case2.diff). The pool is every chunk of that code, so the
search is harder than in a real PR, where only the changed files are searched.
With --pairs, a held-out pairs file of other projects (experiments/data/heldout_a_swe_bench_pairs.json,
heldout_b_slova_pairs.json) is read instead: each pair names its repository and commit, and is
searched only in its own codebase (codebase_pool.py clones a repository once into
data/heldout_repos/, or reads a frozen copy whose files must match their SHA-256).

A setup is one embedding model, one chunk-text format, one query variant and one search method:
- models: local sentence-transformers models (bge-m3, Qwen3-Embedding-0.6B with its query task
  line), bge-m3 on Cloudflare ("cloudflare:@cf/baai/bge-m3") and Voyage ("voyage:voyage-code-4",
  "voyage:voyage-4", key VOYAGE_API_KEY); see retrieval_models.py;
- formats: "raw" (the code as it is) and "header" (a first line "path :: symbol", then the code);
- query variants: "original" (as written), "english" (translated by the LLM; English stays as
  it is), "keywords" (English + likely code names from the LLM, query_rewrite.py) and "quote"
  (as written + the PRD quote, only for pairs that carry one);
- methods: dense (vectors), bm25 (shared words, no model), hybrid (both, fused by Reciprocal Rank
  Fusion) and two-step (files first, then chunks inside the best files); see retrieval_search.py;
- a reranker can reorder the top 30 of chosen setups (--rerank-setups model,format,method,variant);
  two run on this CPU, voyage:rerank-3 and cloudflare:@cf/baai/bge-reranker-base in the cloud.
The requirement is the query ("query" role), every chunk a candidate ("passage" role). Negatives
are skipped: they have no implementing chunk. A requirement without a query of some variant (a
failed LLM rewrite, no quote) is left out of that variant's rows, and the report names it.

--local-only lets no request leave the machine: remote models and rerankers are refused before
any work, and
the LLM rewrites are taken only from those saved by an earlier run.

Vectors are cached in experiments/results/vector_cache/ (git-ignored), one file per model,
revision and kind of text, keyed by the SHA-256 of each text: a rerun with the same inputs calls no
model, and a new search method costs seconds. Reranker scores and LLM rewrites are saved the same
way. A chunk text that appears twice is embedded once and ranked once, so a copy cannot push the
true chunk down.

Per setup and language the report gives recall@5/10/20, the exact 90% interval of recall@5 (how
sure the number is with this few pairs), MRR (mean of 1 / place), the median and worst place of the
implementing chunk, the multi-chunk shares (all parts / any part in the top 5), and the cost:
seconds per PR of 300 chunks on this machine (measured when the vectors were made), dollars per
1,000 PRs at the list price, and whether the code leaves the machine. The report goes
to experiments/results/code_retrieval_{UTC time}.md (git-ignored) and to stdout.
"""

import argparse
import functools
import logging
import math
import os
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from experiments.embedding_models import (
    LOCAL_MODEL_SETTINGS,
    describe_cached_model,
    describe_error,
    describe_hardware,
    download_model,
    load_cached_model,
    make_cloudflare_embedder,
    seed_torch,
)
from experiments.miss_cost import (
    LANGUAGES,
    PAIRS_PATH,
    SOURCE_COMMIT,
    GateItem,
    chunk_item_codebases,
    describe_pairs_path,
    find_alternative_chunks,
    find_implementing_chunk,
    has_commit,
    read_gate_items,
)
from experiments.query_rewrite import RewriteResults, rewrite_queries
from experiments.retrieval_models import (
    CHARACTERS_PER_TOKEN,
    QUERY_INSTRUCTIONS,
    RERANK_DEPTH,
    RERANKER_MODELS,
    VOYAGE_API_KEY_VARIABLE,
    VOYAGE_FREE_TIER,
    VOYAGE_MODEL_PREFIX,
    VOYAGE_TIERS,
    InstructedQueryEmbedder,
    RerankScores,
    VoyageEmbedder,
    VoyageLimits,
    is_remote_reranker,
    make_reranker,
    make_safe_file_part,
    rerank_top,
)
from experiments.retrieval_search import (
    RECALL_CUTOFFS,
    BM25Index,
    PlaceSummary,
    compute_exact_interval,
    compute_similarities,
    fuse_rankings,
    rank_by_scores,
    rank_two_step,
    summarize_places,
)
from prdrift import config
from prdrift.adapters.llm.factory import DEFAULT_MODELS, make_llm_client, read_api_key
from prdrift.adapters.retrieval.cloudflare_embedder import (
    CLOUDFLARE_MODEL_NAME,
    CLOUDFLARE_MODEL_REVISION,
)
from prdrift.adapters.retrieval.sentence_transformers_embedder import (
    LoadedModel,
    SentenceTransformersEmbedder,
    TextEncoder,
)
from prdrift.application.accounting import LEDGER_FILE_NAME, JsonLinesLedger, Ledger
from prdrift.application.embedder import Embedder, rank_by_similarity
from prdrift.application.llm_client import LLMClient
from prdrift.domain.code_chunks import CodeChunk
from prdrift.domain.snapshot import compute_sha256

logger = logging.getLogger(__name__)

# The default model of ADR-0022 first, then its fallback.
GATE_MODELS = (
    "BAAI/bge-m3",
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
)
TEXT_FORMATS = ("raw", "header")
QUERY_VARIANTS = ("original", "english", "keywords", "quote")
SEARCH_METHODS = ("dense", "bm25", "hybrid", "two-step")
# BM25 uses no embedding model: its rows carry this name instead.
BM25_MODEL_NAME = "(no model)"
TOP_K = 5
# Two-step search keeps the chunks of this many best files in front.
TWO_STEP_FILE_COUNT = 3
# Cost columns: a PR of this many chunks, priced per this many PRs.
CHUNKS_PER_PR = 300
PRS_PER_PRICE = 1_000
# List prices in dollars per million input tokens on a paid plan; a local model costs nothing.
EMBEDDING_PRICES_USD_PER_MILLION_TOKENS = {
    CLOUDFLARE_MODEL_NAME: 0.012,
    "voyage:voyage-code-4": 0.12,
    "voyage:voyage-4": 0.06,
}
# One rewrite model for the whole screen: saved rewrites are keyed by model, so every run must
# ask the same one to read them back (and a mix of two models would make variants unequal).
REWRITE_PROVIDER = "anthropic"
RESULTS_DIR = Path("experiments/results")
CACHE_DIR = RESULTS_DIR / "vector_cache"
# The key of the one BM25 index of a pool without codebases (this repository's pairs).
WHOLE_POOL = ""


@dataclass(frozen=True)
class ChunkPool:
    """The chunks searched in, and where each positive's parts sit among them.

    A chunk is one (file, symbol, text): the same text in two files is two chunks, because the
    header format and two-step search read the file and the symbol.
    """

    texts: list[str]
    # One label per chunk, "file:symbol:first-last".
    labels: list[str]
    # The file and symbol of each chunk, for the header format and two-step search.
    paths: list[str]
    symbols: list[str | None]
    # Item id -> the chunk indexes of its implementing chunks (one for a single-chunk positive).
    part_indexes: dict[str, list[int]]
    # For pairs of other projects (held-out sets): the codebase each item searches, and the text
    # indexes of every codebase. Empty for this repository's pairs: they search the whole pool.
    codebase_by_item: dict[str, str] = field(default_factory=dict)
    indexes_by_codebase: dict[str, list[int]] = field(default_factory=dict)
    # Item id -> per part, other chunk indexes that count as that part ("also_contains"): a
    # function split between two overlapping windows is found in either.
    alternative_indexes: dict[str, list[list[int]]] = field(default_factory=dict)


@dataclass(frozen=True)
class CacheKey:
    """What a cached vector depends on besides its text: model, revision, kind and settings."""

    model_name: str
    revision: str
    # "chunks-raw", "chunks-header", "queries-en-original", ...
    kind: str
    # How a local model was run (number format, input limit); empty for an API model.
    settings: str = ""


@dataclass(frozen=True)
class EmbeddedTexts:
    """Vectors of a list of texts, and the measured seconds one text took to embed."""

    vectors: list[list[float]]
    # None when no text of this kind was ever timed (an empty list).
    seconds_per_text: float | None
    newly_embedded_count: int


@dataclass(frozen=True)
class ModelSource:
    """One embedding model ready to embed, with what the cost columns need to know about it."""

    model_name: str
    revision: str
    passage_embedder: Embedder
    query_embedder: Embedder
    is_remote: bool
    # Added to the cache kind of queries when the model changes them (a query task line).
    query_kind_suffix: str = ""
    # How a local model is run; part of every cache key of its vectors.
    settings: str = ""
    # Set when the chunk vectors were made elsewhere (a Colab GPU) and imported: the settings of
    # their cache key. Queries keep the settings above; they are embedded on this machine.
    chunk_settings: str | None = None


@dataclass(frozen=True)
class QuerySet:
    """The queries of one language and variant, and the requirements left without one."""

    # Item id -> query text, in the order of the positives.
    texts: dict[str, str]
    # Item id -> why it has no query of this variant.
    dropped: dict[str, str]


@dataclass(frozen=True)
class RerankSetup:
    """One setup whose top 30 a reranker reorders, as given on the command line."""

    model_name: str
    text_format: str
    method: str
    query_variant: str


@dataclass
class RunSettings:
    """What one run measures beyond the model list."""

    text_formats: list[str]
    methods: list[str]
    query_variants: list[str] = field(default_factory=lambda: ["original"])
    rerank_scores: list[RerankScores] = field(default_factory=list)
    rerank_setups: list[RerankSetup] = field(default_factory=list)
    cache_dir: Path = CACHE_DIR


@dataclass(frozen=True)
class LanguageScores:
    """Where the implementing chunks of one language landed for one setup."""

    single: PlaceSummary
    # Item id -> place of its implementing chunk, for the single-chunk positives.
    single_places: dict[str, int]
    multi_count: int
    all_parts_share: float | None
    any_part_share: float | None


@dataclass(frozen=True)
class SetupResult:
    """One row of the report: a setup in one language, with its quality and its cost."""

    model_name: str
    revision: str
    text_format: str
    method: str
    language: str
    scores: LanguageScores
    seconds_per_pr: float | None
    dollars_per_thousand_prs: float | None
    is_remote: bool
    query_variant: str = "original"
    # Item id -> why the requirement is not in this row.
    dropped: dict[str, str] = field(default_factory=dict)
    # For a reranked row: how many queries got a different top 5 than without the reranker.
    changed_top_count: int | None = None
    # For a reranked row: the reranker's own seconds per requirement (its top 30), measured when
    # the scores were made; None when no saved score carries a time.
    rerank_seconds_per_query: float | None = None


@dataclass
class RunResults:
    """Every row of a run, and the models that could not be measured with the reason."""

    rows: list[SetupResult] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    # Setups that got no row, with the reason (every requirement lacked a query of the variant).
    notes: list[str] = field(default_factory=list)


def label_chunk(chunk: CodeChunk) -> str:
    """Return a short name of a chunk: its file name, symbol and lines."""
    file_name = chunk.path.rsplit("/", maxsplit=1)[-1]
    return f"{file_name}:{chunk.symbol_name or '-'}:{chunk.start_line}-{chunk.end_line}"


def make_chunk_key(chunk: CodeChunk) -> tuple[str, str | None, str]:
    """Return what makes a chunk one entry of a pool: its file, its symbol and its text."""
    return (chunk.path, chunk.symbol_name, chunk.text)


def build_chunk_pool(
    chunks_by_path: dict[str, list[CodeChunk]], items: Sequence[GateItem]
) -> ChunkPool:
    """Return the chunks of the code and the place of every positive's parts among them.

    A chunk is keyed by file, symbol and text, as in build_codebase_pool: the same text in two
    files stays two chunks, each with its own path and name. The vector cache is keyed by text,
    so the second copy costs no new embedding.
    """
    texts: list[str] = []
    labels: list[str] = []
    paths: list[str] = []
    symbols: list[str | None] = []
    index_by_chunk: dict[tuple[str, str | None, str], int] = {}
    for chunks in chunks_by_path.values():
        for chunk in chunks:
            key = make_chunk_key(chunk)
            if key not in index_by_chunk:
                index_by_chunk[key] = len(texts)
                texts.append(chunk.text)
                labels.append(label_chunk(chunk))
                paths.append(chunk.path)
                symbols.append(chunk.symbol_name)

    part_indexes: dict[str, list[int]] = {}
    alternative_indexes: dict[str, list[list[int]]] = {}
    for item in items:
        if item.is_negative:
            continue
        indexes, alternatives = resolve_parts(
            item, chunks_by_path, lambda chunk: index_by_chunk[make_chunk_key(chunk)]
        )
        part_indexes[item.item_id] = indexes
        alternative_indexes[item.item_id] = alternatives
    return ChunkPool(
        texts, labels, paths, symbols, part_indexes, alternative_indexes=alternative_indexes
    )


def resolve_parts(
    item: GateItem,
    chunks_by_path: dict[str, list[CodeChunk]],
    index_of: Callable[[CodeChunk], int],
) -> tuple[list[int], list[list[int]]]:
    """Return the pool index of every part of an item, and per part the indexes of its alternatives."""
    indexes = []
    alternatives = []
    for part in item.parts:
        if part.path not in chunks_by_path:
            raise ValueError(f"{item.item_id}: {part.path} is not in its codebase")
        file_chunks = chunks_by_path[part.path]
        indexes.append(index_of(find_implementing_chunk(file_chunks, item.item_id, part)))
        alternatives.append(
            [index_of(chunk) for chunk in find_alternative_chunks(file_chunks, item.item_id, part)]
        )
    return indexes, alternatives


def build_codebase_pool(
    chunks_by_codebase: dict[str, dict[str, list[CodeChunk]]],
    codebase_by_item: dict[str, str],
    items: Sequence[GateItem],
) -> ChunkPool:
    """Return one pool over several codebases, where each item is searched in its own codebase.

    A chunk found in two codebases with the same file, symbol and text (an unchanged function in
    two commits) is stored once and belongs to both. The same text in another file or under
    another name stays a separate chunk: the header format and two-step search read its path.
    """
    texts: list[str] = []
    labels: list[str] = []
    paths: list[str] = []
    symbols: list[str | None] = []
    index_by_chunk: dict[tuple[str, str | None, str], int] = {}
    indexes_by_codebase: dict[str, list[int]] = {}
    for codebase, chunks_by_path in chunks_by_codebase.items():
        codebase_indexes: list[int] = []
        for chunks in chunks_by_path.values():
            for chunk in chunks:
                key = make_chunk_key(chunk)
                if key not in index_by_chunk:
                    index_by_chunk[key] = len(texts)
                    texts.append(chunk.text)
                    labels.append(label_chunk(chunk))
                    paths.append(chunk.path)
                    symbols.append(chunk.symbol_name)
                codebase_indexes.append(index_by_chunk[key])
        # dict.fromkeys drops a text repeated inside one codebase and keeps the order.
        indexes_by_codebase[codebase] = list(dict.fromkeys(codebase_indexes))

    part_indexes: dict[str, list[int]] = {}
    alternative_indexes: dict[str, list[list[int]]] = {}
    for item in items:
        if item.is_negative:
            continue
        indexes, alternatives = resolve_parts(
            item,
            chunks_by_codebase[codebase_by_item[item.item_id]],
            lambda chunk: index_by_chunk[make_chunk_key(chunk)],
        )
        part_indexes[item.item_id] = indexes
        alternative_indexes[item.item_id] = alternatives
    return ChunkPool(
        texts,
        labels,
        paths,
        symbols,
        part_indexes,
        codebase_by_item,
        indexes_by_codebase,
        alternative_indexes,
    )


def build_bm25_indexes(pool: ChunkPool, text_format: str) -> dict[str, BM25Index]:
    """Return a BM25 index per codebase ("" = the whole pool): word weights come from one codebase."""
    chunk_texts = format_chunk_texts(pool, text_format)
    if not pool.indexes_by_codebase:
        return {WHOLE_POOL: BM25Index(chunk_texts)}
    return {
        codebase: BM25Index([chunk_texts[index] for index in indexes])
        for codebase, indexes in pool.indexes_by_codebase.items()
    }


def format_chunk_texts(pool: ChunkPool, text_format: str) -> list[str]:
    """Return the pool texts as the embedder sees them: raw, or with a "path :: symbol" line."""
    if text_format == "raw":
        return list(pool.texts)
    if text_format == "header":
        return [
            f"{path} :: {symbol or 'top level'}\n{text}"
            for path, symbol, text in zip(pool.paths, pool.symbols, pool.texts, strict=True)
        ]
    raise ValueError(f"unknown text format {text_format!r}; known: {', '.join(TEXT_FORMATS)}")


def hash_text(text: str) -> str:
    """Return the SHA-256 of a text as hex: the cache key of its vector."""
    return compute_sha256(text.encode("utf-8"))


def make_cache_path(cache_dir: Path, key: CacheKey) -> Path:
    """Return the cache file of one key; unsafe characters become "_"."""
    parts = [key.model_name, key.revision[:12], key.kind]
    if key.settings:
        parts.append(key.settings)
    safe_parts = [make_safe_file_part(part) for part in parts]
    return cache_dir / f"{'__'.join(safe_parts)}.npz"


@dataclass
class VectorCache:
    """The cached vectors of one cache key, and the time it took to make them."""

    key: CacheKey
    vectors_by_hash: dict[str, list[float]] = field(default_factory=dict)
    embedded_seconds: float = 0.0
    embedded_count: int = 0

    @property
    def seconds_per_text(self) -> float | None:
        """Return the measured mean time per text, or None when nothing was timed."""
        if self.embedded_count == 0:
            return None
        return self.embedded_seconds / self.embedded_count


def read_vector_cache(cache_dir: Path, key: CacheKey) -> VectorCache:
    """Return the cache of one key; a missing file or a file made for another key gives an empty one.

    The file name already holds the key, but a renamed or copied file must still never lend its
    vectors to another model or format, so the key stored inside is compared too.
    """
    path = make_cache_path(cache_dir, key)
    if not path.exists():
        return VectorCache(key)
    with np.load(path, allow_pickle=False) as stored:
        # Files written before settings were part of the key have none.
        stored_settings = str(stored["settings"]) if "settings" in stored.files else ""
        stored_key = CacheKey(
            str(stored["model_name"]),
            str(stored["revision"]),
            str(stored["kind"]),
            stored_settings,
        )
        if stored_key != key:
            logger.warning("Cache file %s was made for %s, not %s: ignored", path, stored_key, key)
            return VectorCache(key)
        hashes = [str(text_hash) for text_hash in stored["hashes"]]
        vectors = stored["vectors"].tolist()
        return VectorCache(
            key,
            vectors_by_hash=dict(zip(hashes, vectors, strict=True)),
            embedded_seconds=float(stored["embedded_seconds"]),
            embedded_count=int(stored["embedded_count"]),
        )


def write_vector_cache(cache_dir: Path, cache: VectorCache) -> None:
    """Write one cache file, its key inside next to the vectors.

    The file is written beside the old one and then put in its place in one step (os.replace),
    so a run stopped in the middle of a write leaves the old file whole, never a broken one.
    """
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = make_cache_path(cache_dir, cache.key)
    # np.savez adds ".npz" to a name without it, so the temporary name keeps that ending.
    temporary_path = path.with_name(f"{path.stem}.partial.npz")
    np.savez(
        temporary_path,
        model_name=np.array(cache.key.model_name),
        revision=np.array(cache.key.revision),
        kind=np.array(cache.key.kind),
        settings=np.array(cache.key.settings),
        hashes=np.array(list(cache.vectors_by_hash)),
        vectors=np.array(list(cache.vectors_by_hash.values()), dtype=np.float64),
        embedded_seconds=np.array(cache.embedded_seconds),
        embedded_count=np.array(cache.embedded_count),
    )
    os.replace(temporary_path, path)


SAVE_EVERY_TEXTS = 100
"""How many newly embedded texts are written to the cache at a time."""


def count_waited_seconds(embedder: Embedder) -> float:
    """Return the seconds an embedder has spent waiting for a rate limit (0 for the others)."""
    if isinstance(embedder, VoyageEmbedder):
        return embedder.waited_seconds
    return 0.0


def embed_with_cache(
    texts: Sequence[str], embedder: Embedder, key: CacheKey, cache_dir: Path
) -> EmbeddedTexts:
    """Return a vector per text; only texts missing from the cache go to the embedder, timed."""
    cache = read_vector_cache(cache_dir, key)
    hashes = [hash_text(text) for text in texts]
    # dict.fromkeys keeps the first position of every missing text and drops repeats.
    missing = list(
        dict.fromkeys(
            text
            for text, text_hash in zip(texts, hashes, strict=True)
            if text_hash not in cache.vectors_by_hash
        )
    )
    if missing:
        logger.info("%s, %s: embedding %d new texts", key.model_name, key.kind, len(missing))
    # Saved part by part: a stopped run (sleep, shutdown, an API error) keeps what it embedded.
    for start in range(0, len(missing), SAVE_EVERY_TEXTS):
        part = missing[start : start + SAVE_EVERY_TEXTS]
        waited_before = count_waited_seconds(embedder)
        started = time.perf_counter()
        new_vectors = embedder.embed(part)
        # Rate-limit waits of a free tier say nothing about the model's speed: leave them out.
        waited = count_waited_seconds(embedder) - waited_before
        cache.embedded_seconds += time.perf_counter() - started - waited
        cache.embedded_count += len(part)
        for text, vector in zip(part, new_vectors, strict=True):
            cache.vectors_by_hash[hash_text(text)] = [float(value) for value in vector]
        write_vector_cache(cache_dir, cache)
        logger.info(
            "%s, %s: %d of %d saved",
            key.model_name,
            key.kind,
            start + len(part),
            len(missing),
        )
    return EmbeddedTexts(
        vectors=[cache.vectors_by_hash[text_hash] for text_hash in hashes],
        seconds_per_text=cache.seconds_per_text,
        newly_embedded_count=len(missing),
    )


def list_accepted_indexes(pool: ChunkPool, item_id: str) -> list[set[int]]:
    """Return, per part of an item, the pool indexes that count as finding it (its alternatives too)."""
    alternatives = pool.alternative_indexes.get(item_id, [])
    accepted = []
    for part_number, index in enumerate(pool.part_indexes[item_id]):
        extra = alternatives[part_number] if part_number < len(alternatives) else []
        accepted.append({index, *extra})
    return accepted


def score_rankings(
    positives: Sequence[GateItem], pool: ChunkPool, rankings: Sequence[Sequence[int]]
) -> LanguageScores:
    """Return where the implementing chunks landed, from one ranking per positive."""
    if len(positives) != len(rankings):
        raise ValueError(f"got {len(positives)} positives but {len(rankings)} rankings")
    single_places: dict[str, int] = {}
    all_parts_count = 0
    any_part_count = 0
    multi_count = 0
    for item, ranking in zip(positives, rankings, strict=True):
        accepted_by_part = list_accepted_indexes(pool, item.item_id)
        if item.is_multi_chunk:
            multi_count += 1
            top_indexes = set(ranking[:TOP_K])
            if all(accepted & top_indexes for accepted in accepted_by_part):
                all_parts_count += 1
            if any(accepted & top_indexes for accepted in accepted_by_part):
                any_part_count += 1
            continue
        place_by_index = {index: place for place, index in enumerate(ranking, start=1)}
        single_places[item.item_id] = min(place_by_index[index] for index in accepted_by_part[0])
    if not single_places:
        raise ValueError("no single-chunk positive to score")
    all_parts_share = None
    any_part_share = None
    if multi_count:
        all_parts_share = all_parts_count / multi_count
        any_part_share = any_part_count / multi_count
    return LanguageScores(
        single=summarize_places(list(single_places.values())),
        single_places=single_places,
        multi_count=multi_count,
        all_parts_share=all_parts_share,
        any_part_share=any_part_share,
    )


def rank_in_codebase(
    method: str,
    item_id: str,
    query_vector: Sequence[float],
    query_text: str,
    chunk_vectors: Sequence[Sequence[float]],
    bm25_indexes: dict[str, BM25Index],
    pool: ChunkPool,
) -> list[int]:
    """Return the ranking of the item's own codebase (the whole pool for this repository's pairs).

    The places are pool indexes, so the scores and the rerankers need not know about codebases.
    """
    codebase = pool.codebase_by_item.get(item_id)
    if codebase is None:
        return rank_for_method(
            method, query_vector, query_text, chunk_vectors, bm25_indexes[WHOLE_POOL], pool.paths
        )
    candidates = pool.indexes_by_codebase[codebase]
    local_ranking = rank_for_method(
        method,
        query_vector,
        query_text,
        [chunk_vectors[index] for index in candidates] if chunk_vectors else [],
        bm25_indexes[codebase],
        [pool.paths[index] for index in candidates],
    )
    return [candidates[local_index] for local_index in local_ranking]


def rank_for_method(
    method: str,
    query_vector: Sequence[float],
    query_text: str,
    chunk_vectors: Sequence[Sequence[float]],
    bm25_index: BM25Index,
    paths: Sequence[str],
) -> list[int]:
    """Return the ranking of the given chunks for one query by one search method."""
    if method == "dense":
        return rank_by_similarity(query_vector, chunk_vectors)
    if method == "bm25":
        return rank_by_scores(bm25_index.score(query_text))
    if method == "hybrid":
        dense_ranking = rank_by_similarity(query_vector, chunk_vectors)
        bm25_ranking = rank_by_scores(bm25_index.score(query_text))
        return fuse_rankings([dense_ranking, bm25_ranking])
    if method == "two-step":
        similarities = compute_similarities(query_vector, chunk_vectors)
        return rank_two_step(similarities, list(paths), TWO_STEP_FILE_COUNT)
    raise ValueError(f"unknown search method {method!r}; known: {', '.join(SEARCH_METHODS)}")


def estimate_dollars_per_thousand_prs(model_name: str, chunk_texts: Sequence[str]) -> float:
    """Return the list price of embedding 1,000 PRs of 300 chunks like these; 0.0 for local."""
    price = EMBEDDING_PRICES_USD_PER_MILLION_TOKENS.get(model_name, 0.0)
    if not chunk_texts:
        return 0.0
    average_tokens = (
        sum(len(text) for text in chunk_texts) / len(chunk_texts) / CHARACTERS_PER_TOKEN
    )
    return price * average_tokens * CHUNKS_PER_PR * PRS_PER_PRICE / 1_000_000


def build_query_set(
    positives: Sequence[GateItem], language: str, variant: str, rewrites: RewriteResults
) -> QuerySet:
    """Return the query of every positive for one language and variant, or why it has none."""
    texts: dict[str, str] = {}
    dropped: dict[str, str] = {}
    for item in positives:
        original = item.texts[language]
        rewrite = rewrites.rewrites.get(original)
        missing_rewrite = rewrites.failures.get(original, "no LLM rewrite was asked for")
        # English needs no translation: the original is already the English text.
        if variant == "original" or (variant == "english" and language == "en"):
            texts[item.item_id] = original
        elif variant == "english":
            if rewrite is None:
                dropped[item.item_id] = missing_rewrite
            else:
                texts[item.item_id] = rewrite.english_text
        elif variant == "keywords":
            if rewrite is None:
                dropped[item.item_id] = missing_rewrite
            else:
                english = original if language == "en" else rewrite.english_text
                texts[item.item_id] = f"{english}\n{' '.join(rewrite.keywords)}"
        elif variant == "quote":
            quote = item.quotes.get(language)
            if quote is None:
                dropped[item.item_id] = "the pair carries no quote"
            else:
                texts[item.item_id] = f"{original}\n{quote}"
        else:
            raise ValueError(
                f"unknown query variant {variant!r}; known: {', '.join(QUERY_VARIANTS)}"
            )
    return QuerySet(texts, dropped)


def list_rewrite_texts(items: Sequence[GateItem], query_variants: Sequence[str]) -> list[str]:
    """Return the requirement texts the chosen variants need an LLM rewrite of."""
    texts = []
    for item in items:
        if item.is_negative:
            continue
        for language in LANGUAGES:
            needs_english = "english" in query_variants and language != "en"
            if needs_english or "keywords" in query_variants:
                texts.append(item.texts[language])
    return list(dict.fromkeys(texts))


def shorten_model_name(model_name: str) -> str:
    """Return the last part of a model name, for a method label such as "dense+bge-reranker"."""
    return model_name.rsplit("/", maxsplit=1)[-1]


@dataclass(frozen=True)
class SetupInput:
    """Everything one setup row is made from, before scoring."""

    model_name: str
    revision: str
    is_remote: bool
    text_format: str
    method: str
    language: str
    query_variant: str
    query_set: QuerySet
    positives: list[GateItem]
    rankings: list[list[int]]
    chunk_texts: list[str]
    seconds_per_pr: float | None
    dollars_per_thousand_prs: float | None


def make_setup_rows(setup: SetupInput, pool: ChunkPool, settings: RunSettings) -> list[SetupResult]:
    """Return the row of one setup, and one more row per reranker chosen for it."""
    base_row = SetupResult(
        model_name=setup.model_name,
        revision=setup.revision,
        text_format=setup.text_format,
        method=setup.method,
        language=setup.language,
        scores=score_rankings(setup.positives, pool, setup.rankings),
        seconds_per_pr=setup.seconds_per_pr,
        dollars_per_thousand_prs=setup.dollars_per_thousand_prs,
        is_remote=setup.is_remote,
        query_variant=setup.query_variant,
        dropped=setup.query_set.dropped,
    )
    rows = [base_row]
    chosen = RerankSetup(setup.model_name, setup.text_format, setup.method, setup.query_variant)
    if chosen not in settings.rerank_setups:
        return rows
    for scores in settings.rerank_scores:
        reranked = [
            rerank_top(ranking, setup.query_set.texts[item.item_id], setup.chunk_texts, scores)
            for item, ranking in zip(setup.positives, setup.rankings, strict=True)
        ]
        changed_top_count = sum(
            1
            for before, after in zip(setup.rankings, reranked, strict=True)
            if set(before[:TOP_K]) != set(after[:TOP_K])
        )
        pair_seconds: list[float] = []
        for item, ranking in zip(setup.positives, setup.rankings, strict=True):
            top_texts = [setup.chunk_texts[index] for index in ranking[:RERANK_DEPTH]]
            pair_seconds += scores.find_seconds(setup.query_set.texts[item.item_id], top_texts)
        rerank_seconds_per_query = None
        if pair_seconds:
            rerank_seconds_per_query = sum(pair_seconds) / len(pair_seconds) * RERANK_DEPTH
        rows.append(
            SetupResult(
                model_name=setup.model_name,
                revision=setup.revision,
                text_format=setup.text_format,
                method=f"{setup.method}+{shorten_model_name(scores.reranker.model_name)}",
                language=setup.language,
                scores=score_rankings(setup.positives, pool, reranked),
                seconds_per_pr=setup.seconds_per_pr,
                dollars_per_thousand_prs=setup.dollars_per_thousand_prs,
                # A cloud reranker reads the code too, even when the vectors were made locally.
                is_remote=setup.is_remote or is_remote_reranker(scores.reranker.model_name),
                query_variant=setup.query_variant,
                dropped=setup.query_set.dropped,
                changed_top_count=changed_top_count,
                rerank_seconds_per_query=rerank_seconds_per_query,
            )
        )
    return rows


def has_single_chunk_positive(positives: Sequence[GateItem]) -> bool:
    """Say whether any positive lives in one chunk: recall needs at least one."""
    return any(not item.is_multi_chunk for item in positives)


def measure_source(
    source: ModelSource,
    positives: Sequence[GateItem],
    pool: ChunkPool,
    settings: RunSettings,
    rewrites: RewriteResults,
    bm25_indexes: dict[str, dict[str, BM25Index]],
    notes: list[str],
) -> list[SetupResult]:
    """Score one model in every format, language, query variant and vector-based method."""
    rows = []
    vector_methods = [method for method in settings.methods if method != "bm25"]
    for text_format in settings.text_formats:
        chunk_texts = format_chunk_texts(pool, text_format)
        chunks = embed_with_cache(
            chunk_texts,
            source.passage_embedder,
            CacheKey(
                source.model_name,
                source.revision,
                f"chunks-{text_format}",
                source.chunk_settings or source.settings,
            ),
            settings.cache_dir,
        )
        seconds_per_pr = None
        if chunks.seconds_per_text is not None:
            seconds_per_pr = chunks.seconds_per_text * CHUNKS_PER_PR
        dollars = estimate_dollars_per_thousand_prs(source.model_name, chunk_texts)
        for language in LANGUAGES:
            for variant in settings.query_variants:
                query_set = build_query_set(positives, language, variant, rewrites)
                kept = [item for item in positives if item.item_id in query_set.texts]
                if not has_single_chunk_positive(kept):
                    notes.append(
                        f"{source.model_name} {text_format} {variant} {language}: "
                        "no single-chunk requirement has a query of this variant"
                    )
                    continue
                query_texts = [query_set.texts[item.item_id] for item in kept]
                queries = embed_with_cache(
                    query_texts,
                    source.query_embedder,
                    CacheKey(
                        source.model_name,
                        source.revision,
                        f"queries-{language}-{variant}{source.query_kind_suffix}",
                        source.settings,
                    ),
                    settings.cache_dir,
                )
                for method in vector_methods:
                    rankings = [
                        rank_in_codebase(
                            method,
                            item.item_id,
                            query_vector,
                            query_text,
                            chunks.vectors,
                            bm25_indexes[text_format],
                            pool,
                        )
                        for item, query_vector, query_text in zip(
                            kept, queries.vectors, query_texts, strict=True
                        )
                    ]
                    setup = SetupInput(
                        model_name=source.model_name,
                        revision=source.revision,
                        is_remote=source.is_remote,
                        text_format=text_format,
                        method=method,
                        language=language,
                        query_variant=variant,
                        query_set=query_set,
                        positives=kept,
                        rankings=rankings,
                        chunk_texts=chunk_texts,
                        seconds_per_pr=seconds_per_pr,
                        dollars_per_thousand_prs=dollars,
                    )
                    rows.extend(make_setup_rows(setup, pool, settings))
    return rows


def measure_bm25(
    positives: Sequence[GateItem],
    pool: ChunkPool,
    settings: RunSettings,
    rewrites: RewriteResults,
    bm25_indexes: dict[str, dict[str, BM25Index]],
    notes: list[str],
) -> list[SetupResult]:
    """Score BM25 alone in every format, language and query variant: it needs no model."""
    rows = []
    for text_format in settings.text_formats:
        chunk_texts = format_chunk_texts(pool, text_format)
        for language in LANGUAGES:
            for variant in settings.query_variants:
                query_set = build_query_set(positives, language, variant, rewrites)
                kept = [item for item in positives if item.item_id in query_set.texts]
                if not has_single_chunk_positive(kept):
                    notes.append(
                        f"{BM25_MODEL_NAME} {text_format} {variant} {language}: "
                        "no single-chunk requirement has a query of this variant"
                    )
                    continue
                rankings = [
                    rank_in_codebase(
                        "bm25",
                        item.item_id,
                        [],
                        query_set.texts[item.item_id],
                        [],
                        bm25_indexes[text_format],
                        pool,
                    )
                    for item in kept
                ]
                setup = SetupInput(
                    model_name=BM25_MODEL_NAME,
                    revision="-",
                    is_remote=False,
                    text_format=text_format,
                    method="bm25",
                    language=language,
                    query_variant=variant,
                    query_set=query_set,
                    positives=kept,
                    rankings=rankings,
                    chunk_texts=chunk_texts,
                    seconds_per_pr=0.0,
                    dollars_per_thousand_prs=0.0,
                )
                rows.extend(make_setup_rows(setup, pool, settings))
    return rows


def open_local_model(
    model_name: str,
    download: Callable[[str], None] = download_model,
    load_model: Callable[[str], TextEncoder] = load_cached_model,
    describe_model: Callable[[str], tuple[str, float]] = describe_cached_model,
    imported_chunk_vectors: str | None = None,
) -> ModelSource:
    """Return a local model; it is loaded only when a text is missing from the cache.

    A model with a query task line (Qwen3-Embedding) gets it before every query, and the cache
    kind of its queries names the line, so a changed line never reuses old vectors. With
    imported_chunk_vectors (a label such as "colab-t4"), chunks are read only from the vectors
    imported under that label (colab_vectors.py) and never embedded on this CPU.
    """
    download(model_name)
    revision, _size_mb = describe_model(model_name)

    # Both roles share one loaded model, and a fully cached run never loads it.
    @functools.cache
    def load_once(_name: str) -> LoadedModel:
        return LoadedModel(load_model(model_name), revision=revision)

    query_embedder: Embedder = SentenceTransformersEmbedder(
        model_name, text_role="query", load_model=load_once
    )
    query_kind_suffix = ""
    instruction = QUERY_INSTRUCTIONS.get(model_name)
    if instruction is not None:
        query_embedder = InstructedQueryEmbedder(query_embedder, instruction)
        query_kind_suffix = f"-instructed-{hash_text(instruction)[:8]}"
    passage_embedder: Embedder = SentenceTransformersEmbedder(
        model_name, text_role="passage", load_model=load_once
    )
    chunk_settings = None
    if imported_chunk_vectors is not None:
        passage_embedder = ImportedVectorsOnly(model_name, revision, imported_chunk_vectors)
        chunk_settings = make_imported_settings(imported_chunk_vectors)
    return ModelSource(
        model_name=model_name,
        revision=revision,
        passage_embedder=passage_embedder,
        query_embedder=query_embedder,
        is_remote=False,
        query_kind_suffix=query_kind_suffix,
        settings=LOCAL_MODEL_SETTINGS,
        chunk_settings=chunk_settings,
    )


def make_imported_settings(label: str) -> str:
    """Return the cache settings of chunk vectors made elsewhere, such as on a Colab GPU."""
    return f"{LOCAL_MODEL_SETTINGS} imported from {label}"


class ImportedVectorsOnly(Embedder):
    """Stands in for a local model whose chunk vectors were imported: it refuses to embed.

    A chunk missing from the import would otherwise be embedded on this CPU and filed under the
    GPU's key, mixing the two machines' vectors and seconds.
    """

    provider = "local"

    def __init__(self, model_name: str, revision: str, label: str) -> None:
        self.model_name = model_name
        self.revision = revision
        self.label = label

    @property
    def model_revision(self) -> str:
        """Return the revision the imported vectors were made with."""
        return self.revision

    @property
    def vector_size(self) -> int:
        """Never needed: every vector comes from the cache."""
        raise ValueError(f"{self.model_name}: imported vectors only, no model is loaded")

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Refuse: the texts are missing from the vectors imported under the label."""
        raise ValueError(
            f"{self.model_name}: {len(texts)} chunk texts are not in the vectors imported from "
            f"{self.label}; embed them on Colab and import them first"
        )


def open_cloudflare_model(
    make_embedder: Callable[[], Embedder] = make_cloudflare_embedder,
) -> ModelSource:
    """Return bge-m3 on Cloudflare Workers AI, which has no roles: one embedder for both sides."""
    embedder = make_embedder()
    return ModelSource(
        model_name=CLOUDFLARE_MODEL_NAME,
        revision=CLOUDFLARE_MODEL_REVISION,
        passage_embedder=embedder,
        query_embedder=embedder,
        is_remote=True,
    )


def open_voyage_model(model_name: str, limits: VoyageLimits = VOYAGE_FREE_TIER) -> ModelSource:
    """Return a Voyage model: chunks as documents, requirements as queries."""
    api_key = read_api_key(VOYAGE_API_KEY_VARIABLE)
    passage_embedder = VoyageEmbedder(api_key, model_name, input_type="document", limits=limits)
    return ModelSource(
        model_name=model_name,
        revision=passage_embedder.model_revision,
        passage_embedder=passage_embedder,
        query_embedder=VoyageEmbedder(api_key, model_name, input_type="query", limits=limits),
        is_remote=True,
    )


def is_remote_model(model_name: str) -> bool:
    """Say whether a model runs outside this machine, so the code it embeds leaves it."""
    return model_name == CLOUDFLARE_MODEL_NAME or model_name.startswith(VOYAGE_MODEL_PREFIX)


def refuse_remote_models(model_names: Sequence[str]) -> None:
    """Stop a local-only run before any work when a model would send code off this machine."""
    remote_models = [model_name for model_name in model_names if is_remote_model(model_name)]
    if remote_models:
        raise SystemExit(
            f"--local-only: these models run outside this machine: {', '.join(remote_models)}"
        )


def refuse_remote_rerankers(reranker_names: Sequence[str]) -> None:
    """Stop a local-only run before any work when a reranker would send code off this machine."""
    remote_rerankers = [name for name in reranker_names if is_remote_reranker(name)]
    if remote_rerankers:
        raise SystemExit(
            f"--local-only: these rerankers run outside this machine: {', '.join(remote_rerankers)}"
        )


def open_model_by_name(
    model_name: str,
    imported_chunk_vectors: str | None = None,
    voyage_limits: VoyageLimits = VOYAGE_FREE_TIER,
) -> ModelSource:
    """Return the source of a model name: Cloudflare, Voyage, or a local model."""
    if model_name == CLOUDFLARE_MODEL_NAME:
        return open_cloudflare_model()
    if model_name.startswith(VOYAGE_MODEL_PREFIX):
        return open_voyage_model(model_name, voyage_limits)
    return open_local_model(model_name, imported_chunk_vectors=imported_chunk_vectors)


def run_setups(
    model_names: Sequence[str],
    items: Sequence[GateItem],
    pool: ChunkPool,
    settings: RunSettings,
    rewrites: RewriteResults | None = None,
    open_model: Callable[[str], ModelSource] = open_model_by_name,
) -> RunResults:
    """Score every requested setup; one model that fails does not stop the others."""
    rewrites = rewrites or RewriteResults()
    positives = [item for item in items if not item.is_negative]
    bm25_indexes = {
        text_format: build_bm25_indexes(pool, text_format) for text_format in settings.text_formats
    }
    results = RunResults()
    if "bm25" in settings.methods:
        results.rows.extend(
            measure_bm25(positives, pool, settings, rewrites, bm25_indexes, results.notes)
        )
    if all(method == "bm25" for method in settings.methods):
        return results
    for model_name in model_names:
        source = None
        try:
            source = open_model(model_name)
            results.rows.extend(
                measure_source(
                    source, positives, pool, settings, rewrites, bm25_indexes, results.notes
                )
            )
        # Broad on purpose: a download, load, network or memory error of one model must not stop
        # the comparison of the others; the reason goes into the report.
        except Exception as error:  # noqa: BLE001
            logger.warning("Model %s not measured: %s", model_name, error)
            results.errors[model_name] = describe_error(error)
        finally:
            if source is not None:
                source.passage_embedder.close()
                source.query_embedder.close()
    return results


def format_optional(value: float | None, digits: int) -> str:
    """Return a number with this many digits after the point, or "-" when there is none."""
    if value is None or math.isnan(value):
        return "-"
    return f"{value:.{digits}f}"


def format_recall_interval(scores: LanguageScores) -> str:
    """Return the exact 90% interval of recall@5 as "low-high": how sure the row's recall is."""
    places = scores.single_places.values()
    hit_count = sum(1 for place in places if place <= TOP_K)
    lower, upper = compute_exact_interval(hit_count, len(places))
    return f"{lower:.2f}-{upper:.2f}"


def format_row(row: SetupResult) -> str:
    """Return one setup as a table row."""
    single = row.scores.single
    recall_cells = " | ".join(f"{single.recall_at[cutoff]:.2f}" for cutoff in RECALL_CUTOFFS)
    recall_cells += f" | {format_recall_interval(row.scores)}"
    multi_cell = (
        f"{format_optional(row.scores.all_parts_share, 2)} / "
        f"{format_optional(row.scores.any_part_share, 2)}"
    )
    leaves_cell = "yes" if row.is_remote else "no"
    return (
        f"| {row.model_name} | {row.text_format} | {row.query_variant} | {row.method} "
        f"| {row.language} | {recall_cells} | {single.mrr:.2f} | {single.median_place:g} "
        f"| {single.worst_place} | {multi_cell} | {format_optional(row.seconds_per_pr, 1)} "
        f"| {format_optional(row.dollars_per_thousand_prs, 3)} | {leaves_cell} |"
    )


def name_row(row: SetupResult) -> str:
    """Return the setup of a row in one line, for the lists under the table."""
    return f"{row.model_name} {row.text_format} {row.query_variant} {row.method} {row.language}"


def describe_misses(row: SetupResult) -> str:
    """Return the single-chunk positives outside the top 5 as "id place", worst first."""
    misses = sorted(
        (place, item_id) for item_id, place in row.scores.single_places.items() if place > TOP_K
    )
    return ", ".join(f"{item_id} {place}" for place, item_id in reversed(misses)) or "none"


def describe_reranking(row: SetupResult) -> str:
    """Return what a reranker changed in the top 5, and its own time per requirement."""
    query_count = len(row.scores.single_places) + row.scores.multi_count
    if row.changed_top_count == 0:
        change = "top 5 unchanged for every query: the reranker changed nothing that counts"
    else:
        change = f"top 5 changed for {row.changed_top_count} of {query_count} queries"
    if row.rerank_seconds_per_query is None:
        time_note = "its time was not measured (scores saved without one)"
    else:
        time_note = (
            f"{row.rerank_seconds_per_query:.1f} s per requirement "
            f"({RERANK_DEPTH} chunks) on this machine"
        )
    return f"{change}; {time_note}"


def describe_code_source(pool: ChunkPool) -> str:
    """Return where the pool's code comes from: this repository's commit, or the codebases."""
    if not pool.indexes_by_codebase:
        return f"code of commit: {SOURCE_COMMIT}; pool: {len(pool.texts)} chunks"
    sizes = [len(indexes) for indexes in pool.indexes_by_codebase.values()]
    return (
        f"code: {len(sizes)} codebases (repository at a commit), each item searched in its own; "
        f"{min(sizes)}-{max(sizes)} chunks a codebase, {len(pool.texts)} chunks in all"
    )


def format_report(
    results: RunResults,
    pool: ChunkPool,
    hardware: str,
    now: datetime,
    pairs_path: Path = PAIRS_PATH,
) -> str:
    """Return the Markdown report: settings, one row per setup and language, then the details."""
    recall_headers = " | ".join(f"recall@{cutoff}" for cutoff in RECALL_CUTOFFS)
    lines = [
        f"# Code retrieval recall (retrieval gate, PRD F-10), {now.strftime('%Y-%m-%d %H:%M')} UTC",
        "",
        f"- pairs file: {describe_pairs_path(pairs_path)}",
        f"- {describe_code_source(pool)}",
        (
            f"- two-step keeps the best {TWO_STEP_FILE_COUNT} files; a reranker reorders the top "
            f"{RERANK_DEPTH}; its own time is not in the cost columns but in the Rerankers section"
        ),
        (
            f"- cost: seconds per PR of {CHUNKS_PER_PR} chunks on this machine (measured when the "
            f"vectors were made), dollars per {PRS_PER_PRICE:,} PRs at the list price "
            f"(~{CHARACTERS_PER_TOKEN} characters per token)"
        ),
        f"- hardware: {hardware}",
        (
            f"- recall@{TOP_K} 90%: the exact (Clopper-Pearson) interval of recall@{TOP_K} over "
            "the single-chunk positives; with few pairs even a perfect row only rules out the low end"
        ),
        "",
        (
            f"| Model | Format | Query | Method | Lang | {recall_headers} | recall@{TOP_K} 90% "
            f"| MRR | median | worst "
            f"| multi all / any | s per PR | $ per {PRS_PER_PRICE:,} PRs | code leaves machine |"
        ),
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    lines += [format_row(row) for row in results.rows]
    for model_name, reason in results.errors.items():
        lines.append(f"| {model_name} | not measured: {reason} |")
    revisions = sorted({(row.model_name, row.revision) for row in results.rows})
    lines += ["", "## Model revisions", ""]
    lines += [f"- {model_name}: {revision}" for model_name, revision in revisions]
    reranked_rows = [row for row in results.rows if row.changed_top_count is not None]
    if reranked_rows:
        lines += ["", "## Rerankers", ""]
        lines += [f"- {name_row(row)}: {describe_reranking(row)}" for row in reranked_rows]
    dropped_lines = [
        f"- {name_row(row)}: {item_id} ({reason})"
        for row in results.rows
        for item_id, reason in row.dropped.items()
    ]
    if dropped_lines or results.notes:
        lines += ["", "## Requirements left out of a row", ""]
        lines += dropped_lines + [f"- {note}" for note in results.notes]
    lines += ["", "## Single-chunk positives outside the top 5 (id place)", ""]
    lines += [f"- {name_row(row)}: {describe_misses(row)}" for row in results.rows]
    return "\n".join(lines) + "\n"


def build_pool_for_pairs(items: Sequence[GateItem], pairs_path: Path) -> ChunkPool:
    """Return the pool of a pairs file: this repository's commit, or each pair's own codebase."""
    is_own_repository = all(item.repository is None for item in items)
    if is_own_repository and not has_commit(SOURCE_COMMIT):
        raise SystemExit(f"commit {SOURCE_COMMIT} is not in this clone")
    # The same code cut as the miss-cost judge sees it: one way to cut code for both scripts.
    chunks_by_codebase, codebase_by_item = chunk_item_codebases(list(items), pairs_path)
    if is_own_repository:
        (chunks_by_path,) = chunks_by_codebase.values()
        return build_chunk_pool(chunks_by_path, items)
    return build_codebase_pool(chunks_by_codebase, codebase_by_item, items)


def check_choices(values: Sequence[str], known: Sequence[str], name: str) -> list[str]:
    """Return the values without repeats; any unknown one stops the run before work starts."""
    unknown = [value for value in values if value not in known]
    if unknown:
        raise SystemExit(f"unknown {name}: {', '.join(unknown)}; known: {', '.join(known)}")
    return list(dict.fromkeys(values))


def parse_rerank_setup(value: str, model_names: Sequence[str]) -> RerankSetup:
    """Return a setup given as "model,format,method,variant"; a wrong one stops the run."""
    parts = value.split(",")
    if len(parts) != 4:
        raise SystemExit(f"--rerank-setups {value!r}: expected model,format,method,variant")
    model_name, text_format, method, variant = parts
    if model_name not in [*model_names, BM25_MODEL_NAME]:
        raise SystemExit(f"--rerank-setups {value!r}: model {model_name!r} is not in --models")
    check_choices([text_format], TEXT_FORMATS, "format")
    check_choices([method], SEARCH_METHODS, "method")
    check_choices([variant], QUERY_VARIANTS, "query variant")
    return RerankSetup(model_name, text_format, method, variant)


def make_rewrite_client(
    provider: str,
    is_local_only: bool,
    make_client: Callable[[str], LLMClient] = make_llm_client,
) -> tuple[LLMClient | None, Ledger | None]:
    """Return the LLM client and ledger for rewrites; a local-only run gets neither.

    Without a client, rewrite_queries() reads only the rewrites saved by earlier runs, so no
    requirement text leaves the machine.
    """
    if is_local_only:
        return None, None
    return make_client(provider), JsonLinesLedger(config.DATA_DIR / LEDGER_FILE_NAME)


def parse_arguments() -> argparse.Namespace:
    """Read the command line."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--models", nargs="+", default=list(GATE_MODELS))
    parser.add_argument("--formats", nargs="+", default=list(TEXT_FORMATS))
    parser.add_argument("--variants", nargs="+", default=["original"])
    parser.add_argument("--methods", nargs="+", default=list(SEARCH_METHODS))
    parser.add_argument("--rerankers", nargs="*", default=[])
    parser.add_argument("--rerank-setups", nargs="*", default=[])
    parser.add_argument(
        "--provider",
        default=REWRITE_PROVIDER,
        choices=list(DEFAULT_MODELS),
        help=f"LLM of the query rewrites (default: {REWRITE_PROVIDER}, the one of the whole screen)",
    )
    parser.add_argument("--local-only", action="store_true")
    parser.add_argument(
        "--voyage-tier",
        default="free",
        choices=list(VOYAGE_TIERS),
        help="rate limits of the Voyage account: free (no payment method) or tier-1",
    )
    parser.add_argument(
        "--imported-chunk-vectors",
        metavar="LABEL",
        help="local models read chunk vectors imported by colab_vectors.py under this label",
    )
    parser.add_argument("--cache-dir", type=Path, default=CACHE_DIR)
    parser.add_argument(
        "--pairs",
        type=Path,
        default=PAIRS_PATH,
        help="pairs file; a held-out file names each pair's repository and commit",
    )
    return parser.parse_args()


def main() -> None:
    """Score the requested setups on the pairs file and write the report."""
    arguments = parse_arguments()
    config.configure_logging()
    # The helper modules of the experiments log their progress (Voyage batches) at INFO too.
    logging.getLogger("experiments").setLevel(config.LOG_LEVEL)
    model_names = list(dict.fromkeys(arguments.models))
    if arguments.local_only:
        refuse_remote_models(model_names)
        refuse_remote_rerankers(arguments.rerankers)
    voyage_limits = VOYAGE_TIERS[arguments.voyage_tier]
    settings = RunSettings(
        text_formats=check_choices(arguments.formats, TEXT_FORMATS, "format"),
        methods=check_choices(arguments.methods, SEARCH_METHODS, "method"),
        query_variants=check_choices(arguments.variants, QUERY_VARIANTS, "query variant"),
        rerank_scores=[
            RerankScores(make_reranker(name, read_api_key, voyage_limits))
            for name in check_choices(arguments.rerankers, RERANKER_MODELS, "reranker")
        ],
        rerank_setups=[parse_rerank_setup(value, model_names) for value in arguments.rerank_setups],
        cache_dir=arguments.cache_dir,
    )
    items = read_gate_items(arguments.pairs)
    pool = build_pool_for_pairs(items, arguments.pairs)

    rewrite_texts = list_rewrite_texts(items, settings.query_variants)
    rewrites = RewriteResults()
    if rewrite_texts:
        llm_client, ledger = make_rewrite_client(arguments.provider, arguments.local_only)
        rewrites = rewrite_queries(
            rewrite_texts, DEFAULT_MODELS[arguments.provider], llm_client, ledger
        )
    if any(not is_remote_model(model_name) for model_name in model_names):
        seed_torch()

    open_model = functools.partial(
        open_model_by_name,
        imported_chunk_vectors=arguments.imported_chunk_vectors,
        voyage_limits=voyage_limits,
    )
    results = run_setups(model_names, items, pool, settings, rewrites, open_model)
    if arguments.imported_chunk_vectors is not None:
        results.notes.append(
            f"local models: chunk vectors imported from {arguments.imported_chunk_vectors}; "
            "their seconds per PR were measured there, not on this machine"
        )
    now = datetime.now(UTC)
    report = format_report(results, pool, describe_hardware(), now, arguments.pairs)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    report_path = RESULTS_DIR / f"code_retrieval_{now.strftime('%Y%m%dT%H%M%SZ')}.md"
    report_path.write_text(report, encoding="utf-8")
    print(report)
    print(f"Written to {report_path}")


if __name__ == "__main__":
    main()
