"""Save what the code search returns for every requirement, for the miss-cost judge (PRD F-10).

Run from the repo root:
    uv run --extra embeddings --env-file .env python -m experiments.search_ranking
    uv run --env-file .env python -m experiments.miss_cost --chunks-shown 20 \
        --ranking experiments/results/search_ranking_{model}__{pairs}.json \
        --allowed-false-alarms 0.05 --required-gap-share 0.9

Without a ranking, miss_cost.py surrounds the implementing chunk with random neighbours. A real
search surrounds it with the most similar chunks, which are easier to confuse with it. This script
ranks the code for the negatives too: code_retrieval.py scores only the positives, because a
requirement that is not built has no right place.

The search is the one ADR-0025 chose: dense, "path :: symbol" line above the code, the English
requirement with keywords as the query. Chunk vectors and query rewrites come from the caches of
code_retrieval.py; only what is missing is embedded or asked.
"""

import argparse
import json
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from experiments.code_retrieval import (
    CACHE_DIR,
    RESULTS_DIR,
    REWRITE_PROVIDER,
    CacheKey,
    ChunkPool,
    ModelSource,
    build_pool_for_pairs,
    build_query_set,
    embed_with_cache,
    format_chunk_texts,
    is_remote_model,
    make_rewrite_client,
    open_model_by_name,
    rank_in_codebase,
)
from experiments.embedding_models import seed_torch
from experiments.miss_cost import (
    LANGUAGES,
    PAIRS_PATH,
    GateItem,
    hash_pairs_file,
    read_gate_items,
)
from experiments.query_rewrite import RewriteResults, rewrite_queries
from experiments.retrieval_models import QWEN3_EMBEDDING_MODEL, make_safe_file_part
from prdrift import config
from prdrift.adapters.llm.factory import DEFAULT_MODELS
from prdrift.domain.snapshot import compute_sha256

logger = logging.getLogger(__name__)

TEXT_FORMAT = "header"
QUERY_VARIANT = "keywords"
# Deeper than any number of chunks the judge is asked to show.
RANKING_DEPTH = 50


def rank_items(
    source: ModelSource,
    items: Sequence[GateItem],
    pool: ChunkPool,
    rewrites: RewriteResults,
    cache_dir: Path = CACHE_DIR,
) -> dict[str, dict[str, list[int]]]:
    """Return the best chunks of every item and language as pool indexes, nearest first."""
    chunks = embed_with_cache(
        format_chunk_texts(pool, TEXT_FORMAT),
        source.passage_embedder,
        CacheKey(
            source.model_name,
            source.revision,
            f"chunks-{TEXT_FORMAT}",
            source.settings,
        ),
        cache_dir,
    )
    rankings: dict[str, dict[str, list[int]]] = {item.item_id: {} for item in items}
    for language in LANGUAGES:
        query_set = build_query_set(items, language, QUERY_VARIANT, rewrites)
        if query_set.dropped:
            # A ranking with holes would silently shrink the judge's sample.
            raise SystemExit(f"no {language} query for: {query_set.dropped}")
        query_texts = [query_set.texts[item.item_id] for item in items]
        queries = embed_with_cache(
            query_texts,
            source.query_embedder,
            CacheKey(
                source.model_name,
                source.revision,
                f"queries-{language}-{QUERY_VARIANT}{source.query_kind_suffix}",
                source.settings,
            ),
            cache_dir,
        )
        for item, vector in zip(items, queries.vectors, strict=True):
            ranking = rank_in_codebase(item.item_id, vector, chunks.vectors, pool)
            rankings[item.item_id][language] = ranking[:RANKING_DEPTH]
    return rankings


def make_ranking_file(
    rankings: dict[str, dict[str, list[int]]], pool: ChunkPool, model_name: str, pairs_path: Path
) -> dict[str, Any]:
    """Return the ranking file content: chunks named by file, symbol and text hash, not by index."""
    return {
        "model": model_name,
        "pairs_sha256": hash_pairs_file(pairs_path),
        "depth": RANKING_DEPTH,
        "rankings": {
            item_id: {
                language: [
                    [
                        pool.paths[index],
                        pool.symbols[index],
                        compute_sha256(pool.texts[index].encode("utf-8")),
                    ]
                    for index in ranking
                ]
                for language, ranking in by_language.items()
            }
            for item_id, by_language in rankings.items()
        },
    }


def make_ranking_path(model_name: str, pairs_path: Path) -> Path:
    """Return the ranking file of one model and pairs file, so two sets never share a file."""
    safe_model_name = make_safe_file_part(model_name)
    return RESULTS_DIR / f"search_ranking_{safe_model_name}__{pairs_path.stem}.json"


def parse_arguments() -> argparse.Namespace:
    """Read the command line."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", default=QWEN3_EMBEDDING_MODEL)
    parser.add_argument("--pairs", type=Path, default=PAIRS_PATH)
    return parser.parse_args()


def main() -> None:
    """Rank the code for every requirement of the pairs file and save the ranking."""
    arguments = parse_arguments()
    config.configure_logging()
    items = read_gate_items(arguments.pairs)
    pool = build_pool_for_pairs(items, arguments.pairs)
    texts = [item.texts[language] for item in items for language in LANGUAGES]
    llm_client, ledger = make_rewrite_client(REWRITE_PROVIDER, is_local_only=False)
    rewrites = rewrite_queries(texts, DEFAULT_MODELS[REWRITE_PROVIDER], llm_client, ledger)
    if not is_remote_model(arguments.model):
        seed_torch()
    source = open_model_by_name(arguments.model)
    try:
        rankings = rank_items(source, items, pool, rewrites)
    finally:
        source.passage_embedder.close()
        source.query_embedder.close()
    content = make_ranking_file(rankings, pool, arguments.model, arguments.pairs)
    path = make_ranking_path(arguments.model, arguments.pairs)
    path.write_text(json.dumps(content, indent=1), encoding="utf-8")
    print(f"Written to {path}: {len(rankings)} requirements, top {RANKING_DEPTH}")


if __name__ == "__main__":
    main()
