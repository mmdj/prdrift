"""Code retrieval recall: how well each retrieval setup finds the chunk that implements a requirement.

Run from the repo root (local models need the optional group; the first run downloads them):
    uv run --extra embeddings python -m experiments.code_retrieval
    uv run --extra embeddings python -m experiments.code_retrieval --models BAAI/bge-m3 \
        --formats raw --methods dense
    uv run --env-file .env python -m experiments.code_retrieval --models cloudflare:@cf/baai/bge-m3

This is the recall run of the retrieval gate (PRD F-10; method in
experiments/retrieval_gate_method.md). It reads the pairs file of experiments/miss_cost.py and
cuts the same code: every Python file under src/prdrift as it was in commit SOURCE_COMMIT, plus the
home files that live in a diff (cases/case2.diff). The pool is every chunk of that code, so the
search is harder than in a real PR, where only the changed files are searched.

A setup is one embedding model, one chunk-text format and one search method:
- formats: "raw" (the code as it is) and "header" (a first line "path :: symbol", then the code);
- methods: dense (vectors), bm25 (shared words, no model), hybrid (both, fused by Reciprocal Rank
  Fusion) and two-step (files first, then chunks inside the best files); see retrieval_search.py.
The requirement is the query ("query" role), every chunk a candidate ("passage" role; only E5
models use the roles). Negatives are skipped: they have no implementing chunk.

Vectors are cached in experiments/results/vector_cache/ (git-ignored), one file per model,
revision and kind of text, keyed by the SHA-256 of each text: a rerun with the same inputs calls no
model, and a new search method costs seconds. A chunk text that appears twice is embedded once and
ranked once, so a copy cannot push the true chunk down.

Per setup and language the report gives recall@5/10/20, MRR (mean of 1 / place), the median and
worst place of the implementing chunk, the multi-chunk shares (all parts / any part in the top 5),
and the cost: seconds per PR of 300 chunks on this machine (measured when the vectors were made),
dollars per 1,000 PRs at the list price, and whether the code leaves the machine. The report goes
to experiments/results/code_retrieval_{UTC time}.md (git-ignored) and to stdout.
"""

import argparse
import functools
import hashlib
import logging
import math
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from experiments.embedding_models import (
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
    add_diff_files,
    chunk_repository_at_commit,
    find_implementing_chunk,
    has_commit,
    read_gate_items,
)
from experiments.retrieval_search import (
    RECALL_CUTOFFS,
    BM25Index,
    PlaceSummary,
    compute_similarities,
    fuse_rankings,
    rank_by_scores,
    rank_two_step,
    summarize_places,
)
from prdrift import config
from prdrift.adapters.retrieval.cloudflare_embedder import (
    CLOUDFLARE_MODEL_NAME,
    CLOUDFLARE_MODEL_REVISION,
)
from prdrift.adapters.retrieval.sentence_transformers_embedder import (
    LoadedModel,
    SentenceTransformersEmbedder,
    TextEncoder,
)
from prdrift.application.embedder import Embedder, rank_by_similarity
from prdrift.domain.code_chunks import CodeChunk

logger = logging.getLogger(__name__)

# The default model of ADR-0022 first, then its fallback.
GATE_MODELS = (
    "BAAI/bge-m3",
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
)
TEXT_FORMATS = ("raw", "header")
SEARCH_METHODS = ("dense", "bm25", "hybrid", "two-step")
# BM25 uses no embedding model: its rows carry this name instead.
BM25_MODEL_NAME = "(no model)"
TOP_K = 5
# Two-step search keeps the chunks of this many best files in front.
TWO_STEP_FILE_COUNT = 3
# Cost columns: a PR of this many chunks, priced per this many PRs.
CHUNKS_PER_PR = 300
PRS_PER_PRICE = 1_000
# A rough rule for code and English text; enough for a price column, not for a bill.
CHARACTERS_PER_TOKEN = 4
# List prices in dollars per million input tokens on a paid plan; a local model costs nothing.
EMBEDDING_PRICES_USD_PER_MILLION_TOKENS = {CLOUDFLARE_MODEL_NAME: 0.012}
RESULTS_DIR = Path("experiments/results")
CACHE_DIR = RESULTS_DIR / "vector_cache"


@dataclass(frozen=True)
class ChunkPool:
    """The distinct chunk texts searched in, and where each positive's parts sit among them."""

    texts: list[str]
    # One label per text, "file:symbol:first-last" of the first chunk with that text.
    labels: list[str]
    # The file and symbol of the first chunk with each text, for the header format and two-step.
    paths: list[str]
    symbols: list[str | None]
    # Item id -> the text indexes of its implementing chunks (one for a single-chunk positive).
    part_indexes: dict[str, list[int]]


@dataclass(frozen=True)
class CacheKey:
    """What a cached vector depends on besides its text: model, model revision and kind of text."""

    model_name: str
    revision: str
    # "chunks-raw", "chunks-header", "queries-en-original", ...
    kind: str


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


@dataclass
class RunResults:
    """Every row of a run, and the models that could not be measured with the reason."""

    rows: list[SetupResult] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)


def label_chunk(chunk: CodeChunk) -> str:
    """Return a short name of a chunk: its file name, symbol and lines."""
    file_name = chunk.path.rsplit("/", maxsplit=1)[-1]
    return f"{file_name}:{chunk.symbol_name or '-'}:{chunk.start_line}-{chunk.end_line}"


def build_chunk_pool(
    chunks_by_path: dict[str, list[CodeChunk]], items: Sequence[GateItem]
) -> ChunkPool:
    """Return the distinct chunk texts and the place of every positive's parts among them."""
    texts: list[str] = []
    labels: list[str] = []
    paths: list[str] = []
    symbols: list[str | None] = []
    index_by_text: dict[str, int] = {}
    for chunks in chunks_by_path.values():
        for chunk in chunks:
            if chunk.text not in index_by_text:
                index_by_text[chunk.text] = len(texts)
                texts.append(chunk.text)
                labels.append(label_chunk(chunk))
                paths.append(chunk.path)
                symbols.append(chunk.symbol_name)

    part_indexes: dict[str, list[int]] = {}
    for item in items:
        if item.is_negative:
            continue
        indexes = []
        for part in item.parts:
            chunk = find_implementing_chunk(chunks_by_path[part.path], item.item_id, part)
            indexes.append(index_by_text[chunk.text])
        part_indexes[item.item_id] = indexes
    return ChunkPool(texts, labels, paths, symbols, part_indexes)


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
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def make_cache_path(cache_dir: Path, key: CacheKey) -> Path:
    """Return the cache file of one model, revision and kind; unsafe characters become "_"."""
    parts = [key.model_name, key.revision[:12], key.kind]
    safe_parts = [re.sub(r"[^A-Za-z0-9.-]+", "_", part) for part in parts]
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
        stored_key = CacheKey(
            str(stored["model_name"]), str(stored["revision"]), str(stored["kind"])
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
    """Write one cache file, its key inside next to the vectors."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    np.savez(
        make_cache_path(cache_dir, cache.key),
        model_name=np.array(cache.key.model_name),
        revision=np.array(cache.key.revision),
        kind=np.array(cache.key.kind),
        hashes=np.array(list(cache.vectors_by_hash)),
        vectors=np.array(list(cache.vectors_by_hash.values()), dtype=np.float64),
        embedded_seconds=np.array(cache.embedded_seconds),
        embedded_count=np.array(cache.embedded_count),
    )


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
        started = time.perf_counter()
        new_vectors = embedder.embed(missing)
        cache.embedded_seconds += time.perf_counter() - started
        cache.embedded_count += len(missing)
        for text, vector in zip(missing, new_vectors, strict=True):
            cache.vectors_by_hash[hash_text(text)] = [float(value) for value in vector]
        write_vector_cache(cache_dir, cache)
    return EmbeddedTexts(
        vectors=[cache.vectors_by_hash[text_hash] for text_hash in hashes],
        seconds_per_text=cache.seconds_per_text,
        newly_embedded_count=len(missing),
    )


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
        part_indexes = pool.part_indexes[item.item_id]
        if item.is_multi_chunk:
            multi_count += 1
            top_indexes = set(ranking[:TOP_K])
            if all(index in top_indexes for index in part_indexes):
                all_parts_count += 1
            if any(index in top_indexes for index in part_indexes):
                any_part_count += 1
            continue
        single_places[item.item_id] = list(ranking).index(part_indexes[0]) + 1
    if not single_places:
        raise ValueError("the pairs file has no single-chunk positive")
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


def rank_for_method(
    method: str,
    query_vector: Sequence[float],
    query_text: str,
    chunk_vectors: Sequence[Sequence[float]],
    bm25_index: BM25Index,
    pool: ChunkPool,
) -> list[int]:
    """Return the ranking of the pool for one query by one search method."""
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
        return rank_two_step(similarities, pool.paths, TWO_STEP_FILE_COUNT)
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


def measure_source(
    source: ModelSource,
    positives: Sequence[GateItem],
    pool: ChunkPool,
    text_formats: Sequence[str],
    methods: Sequence[str],
    bm25_indexes: dict[str, BM25Index],
    cache_dir: Path,
) -> list[SetupResult]:
    """Score one model in every format, language and vector-based method."""
    rows = []
    for text_format in text_formats:
        chunk_texts = format_chunk_texts(pool, text_format)
        chunks = embed_with_cache(
            chunk_texts,
            source.passage_embedder,
            CacheKey(source.model_name, source.revision, f"chunks-{text_format}"),
            cache_dir,
        )
        seconds_per_pr = None
        if chunks.seconds_per_text is not None:
            seconds_per_pr = chunks.seconds_per_text * CHUNKS_PER_PR
        dollars = estimate_dollars_per_thousand_prs(source.model_name, chunk_texts)
        for language in LANGUAGES:
            query_texts = [item.texts[language] for item in positives]
            queries = embed_with_cache(
                query_texts,
                source.query_embedder,
                CacheKey(source.model_name, source.revision, f"queries-{language}-original"),
                cache_dir,
            )
            for method in methods:
                if method == "bm25":
                    continue
                rankings = [
                    rank_for_method(
                        method,
                        query_vector,
                        query_text,
                        chunks.vectors,
                        bm25_indexes[text_format],
                        pool,
                    )
                    for query_vector, query_text in zip(queries.vectors, query_texts, strict=True)
                ]
                rows.append(
                    SetupResult(
                        model_name=source.model_name,
                        revision=source.revision,
                        text_format=text_format,
                        method=method,
                        language=language,
                        scores=score_rankings(positives, pool, rankings),
                        seconds_per_pr=seconds_per_pr,
                        dollars_per_thousand_prs=dollars,
                        is_remote=source.is_remote,
                    )
                )
    return rows


def measure_bm25(
    positives: Sequence[GateItem],
    pool: ChunkPool,
    text_formats: Sequence[str],
    bm25_indexes: dict[str, BM25Index],
) -> list[SetupResult]:
    """Score BM25 alone in every format and language: it needs no model."""
    rows = []
    for text_format in text_formats:
        for language in LANGUAGES:
            rankings = [
                rank_by_scores(bm25_indexes[text_format].score(item.texts[language]))
                for item in positives
            ]
            rows.append(
                SetupResult(
                    model_name=BM25_MODEL_NAME,
                    revision="-",
                    text_format=text_format,
                    method="bm25",
                    language=language,
                    scores=score_rankings(positives, pool, rankings),
                    seconds_per_pr=0.0,
                    dollars_per_thousand_prs=0.0,
                    is_remote=False,
                )
            )
    return rows


def open_local_model(
    model_name: str,
    download: Callable[[str], None] = download_model,
    load_model: Callable[[str], TextEncoder] = load_cached_model,
    describe_model: Callable[[str], tuple[str, float]] = describe_cached_model,
) -> ModelSource:
    """Return a local model; it is loaded only when a text is missing from the cache."""
    download(model_name)
    revision, _size_mb = describe_model(model_name)

    # Both roles share one loaded model, and a fully cached run never loads it.
    @functools.cache
    def load_once(_name: str) -> LoadedModel:
        return LoadedModel(load_model(model_name), revision=revision)

    return ModelSource(
        model_name=model_name,
        revision=revision,
        passage_embedder=SentenceTransformersEmbedder(
            model_name, text_role="passage", load_model=load_once
        ),
        query_embedder=SentenceTransformersEmbedder(
            model_name, text_role="query", load_model=load_once
        ),
        is_remote=False,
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


def run_setups(
    model_names: Sequence[str],
    items: Sequence[GateItem],
    pool: ChunkPool,
    text_formats: Sequence[str],
    methods: Sequence[str],
    cache_dir: Path = CACHE_DIR,
    open_model: Callable[[str], ModelSource] | None = None,
) -> RunResults:
    """Score every requested setup; one model that fails does not stop the others."""
    positives = [item for item in items if not item.is_negative]
    bm25_indexes = {
        text_format: BM25Index(format_chunk_texts(pool, text_format))
        for text_format in text_formats
    }
    results = RunResults()
    if "bm25" in methods:
        results.rows.extend(measure_bm25(positives, pool, text_formats, bm25_indexes))
    vector_methods = [method for method in methods if method != "bm25"]
    if not vector_methods:
        return results
    for model_name in model_names:
        try:
            if open_model is not None:
                source = open_model(model_name)
            elif model_name == CLOUDFLARE_MODEL_NAME:
                source = open_cloudflare_model()
            else:
                source = open_local_model(model_name)
            results.rows.extend(
                measure_source(
                    source, positives, pool, text_formats, vector_methods, bm25_indexes, cache_dir
                )
            )
        # Broad on purpose: a download, load or memory error of one model must not stop the
        # comparison of the others; the reason goes into the report.
        except Exception as error:  # noqa: BLE001
            logger.warning("Model %s not measured: %s", model_name, error)
            results.errors[model_name] = describe_error(error)
    return results


def format_optional(value: float | None, digits: int) -> str:
    """Return a number with this many digits after the point, or "-" when there is none."""
    if value is None or math.isnan(value):
        return "-"
    return f"{value:.{digits}f}"


def format_row(row: SetupResult) -> str:
    """Return one setup as a table row."""
    single = row.scores.single
    recall_cells = " | ".join(f"{single.recall_at[cutoff]:.2f}" for cutoff in RECALL_CUTOFFS)
    multi_cell = (
        f"{format_optional(row.scores.all_parts_share, 2)} / "
        f"{format_optional(row.scores.any_part_share, 2)}"
    )
    leaves_cell = "yes" if row.is_remote else "no"
    return (
        f"| {row.model_name} | {row.text_format} | {row.method} | {row.language} | {recall_cells} "
        f"| {single.mrr:.2f} | {single.median_place:g} | {single.worst_place} | {multi_cell} "
        f"| {format_optional(row.seconds_per_pr, 1)} "
        f"| {format_optional(row.dollars_per_thousand_prs, 3)} | {leaves_cell} |"
    )


def describe_misses(row: SetupResult) -> str:
    """Return the single-chunk positives outside the top 5 as "id place", worst first."""
    misses = sorted(
        (place, item_id) for item_id, place in row.scores.single_places.items() if place > TOP_K
    )
    return ", ".join(f"{item_id} {place}" for place, item_id in reversed(misses)) or "none"


def format_report(results: RunResults, pool: ChunkPool, hardware: str, now: datetime) -> str:
    """Return the Markdown report: settings, one row per setup and language, then the misses."""
    recall_headers = " | ".join(f"recall@{cutoff}" for cutoff in RECALL_CUTOFFS)
    lines = [
        f"# Code retrieval recall (retrieval gate, PRD F-10), {now.strftime('%Y-%m-%d %H:%M')} UTC",
        "",
        f"- pairs file: {PAIRS_PATH.relative_to(PAIRS_PATH.parents[2]).as_posix()}",
        f"- code of commit: {SOURCE_COMMIT}; pool: {len(pool.texts)} distinct chunk texts",
        f"- query = requirement text as written; two-step keeps the best {TWO_STEP_FILE_COUNT} files",
        (
            f"- cost: seconds per PR of {CHUNKS_PER_PR} chunks on this machine (measured when the "
            f"vectors were made), dollars per {PRS_PER_PRICE:,} PRs at the list price "
            f"(~{CHARACTERS_PER_TOKEN} characters per token)"
        ),
        f"- hardware: {hardware}",
        "",
        (
            f"| Model | Format | Method | Lang | {recall_headers} | MRR | median | worst "
            f"| multi all / any | s per PR | $ per {PRS_PER_PRICE:,} PRs | code leaves machine |"
        ),
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    lines += [format_row(row) for row in results.rows]
    for model_name, reason in results.errors.items():
        lines.append(f"| {model_name} | not measured: {reason} |")
    revisions = sorted({(row.model_name, row.revision) for row in results.rows})
    lines += ["", "## Model revisions", ""]
    lines += [f"- {model_name}: {revision}" for model_name, revision in revisions]
    lines += ["", "## Single-chunk positives outside the top 5 (id place)", ""]
    lines += [
        f"- {row.model_name} {row.text_format} {row.method} {row.language}: {describe_misses(row)}"
        for row in results.rows
    ]
    return "\n".join(lines) + "\n"


def check_choices(values: Sequence[str], known: Sequence[str], name: str) -> list[str]:
    """Return the values; any unknown one stops the run before work starts."""
    unknown = [value for value in values if value not in known]
    if unknown:
        raise SystemExit(f"unknown {name}: {', '.join(unknown)}; known: {', '.join(known)}")
    return list(values)


def main() -> None:
    """Score the requested setups on the pairs file and write the report."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--models", nargs="+", default=list(GATE_MODELS))
    parser.add_argument("--formats", nargs="+", default=list(TEXT_FORMATS))
    parser.add_argument("--methods", nargs="+", default=list(SEARCH_METHODS))
    parser.add_argument("--cache-dir", type=Path, default=CACHE_DIR)
    arguments = parser.parse_args()
    config.configure_logging()
    text_formats = check_choices(arguments.formats, TEXT_FORMATS, "format")
    methods = check_choices(arguments.methods, SEARCH_METHODS, "method")

    if not has_commit(SOURCE_COMMIT):
        parser.error(f"commit {SOURCE_COMMIT} is not in this clone")
    items = read_gate_items()
    chunks_by_path = add_diff_files(chunk_repository_at_commit(SOURCE_COMMIT), items)
    pool = build_chunk_pool(chunks_by_path, items)
    if any(model_name != CLOUDFLARE_MODEL_NAME for model_name in arguments.models):
        seed_torch()

    results = run_setups(
        arguments.models, items, pool, text_formats, methods, cache_dir=arguments.cache_dir
    )
    now = datetime.now(UTC)
    report = format_report(results, pool, describe_hardware(), now)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    report_path = RESULTS_DIR / f"code_retrieval_{now.strftime('%Y%m%dT%H%M%SZ')}.md"
    report_path.write_text(report, encoding="utf-8")
    print(report)
    print(f"Written to {report_path}")


if __name__ == "__main__":
    main()
