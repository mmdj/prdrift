"""Move chunk embedding of a large held-out pool to a Colab GPU: export the texts, import vectors.

Run from the repo root:
    uv run python -m experiments.colab_vectors export \
        --pairs experiments/data/heldout_a_swe_bench_pairs.json
    uv run python -m experiments.colab_vectors import data/colab/bge-m3.npz --label colab-t4
    uv run python -m experiments.code_retrieval --models BAAI/bge-m3 --formats header \
        --pairs experiments/data/heldout_a_swe_bench_pairs.json --imported-chunk-vectors colab-t4

Set (a) holds about 16,800 chunk texts; local models embed them on this CPU in hours, and the
CPU overheats under long loads. "export" writes the formatted chunk texts with their SHA-256
and the cached revision of each local model to data/colab/ (git-ignored): only the code of the
held-out codebases, none of PRDrift's. experiments/colab_embed_chunks.py embeds them on Colab.
"import" checks the vectors and adds them to the vector cache under a key of their own
("... imported from {label}"), so their GPU seconds never mix with the CPU seconds of a key, and
code_retrieval.py --imported-chunk-vectors reads that key for chunks; queries are still embedded
here (a few dozen texts).
"""

import argparse
import json
from collections.abc import Callable
from pathlib import Path

import numpy as np

from experiments.code_retrieval import (
    CACHE_DIR,
    TEXT_FORMATS,
    CacheKey,
    build_pool_for_pairs,
    format_chunk_texts,
    hash_text,
    make_imported_settings,
    read_vector_cache,
    write_vector_cache,
)
from experiments.embedding_models import describe_cached_model
from experiments.miss_cost import read_gate_items
from prdrift import config
from prdrift.application.embedder import BadVectorError, check_vectors

EXPORT_DIR = config.DATA_DIR / "colab"
# The two local finalists of the free mode (experiments/retrieval_gate_method.md, stage 1).
DEFAULT_MODELS = ("BAAI/bge-m3", "Qwen/Qwen3-Embedding-0.6B")


def export_texts(
    pairs_path: Path,
    text_format: str,
    model_names: list[str],
    out_path: Path,
    describe_model: Callable[[str], tuple[str, float]] = describe_cached_model,
) -> int:
    """Write the distinct chunk texts of a pairs file and the models' revisions; return the count."""
    items = read_gate_items(pairs_path)
    pool = build_pool_for_pairs(items, pairs_path)
    # dict.fromkeys drops a text repeated in several codebases and keeps the order.
    texts = list(dict.fromkeys(format_chunk_texts(pool, text_format)))
    exported = {
        "pairs_file": pairs_path.as_posix(),
        "text_format": text_format,
        "models": {name: describe_model(name)[0] for name in model_names},
        "texts": [{"hash": hash_text(text), "text": text} for text in texts],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(exported, ensure_ascii=False), encoding="utf-8")
    return len(texts)


def import_vectors(
    vectors_path: Path,
    label: str,
    cache_dir: Path = CACHE_DIR,
    describe_model: Callable[[str], tuple[str, float]] = describe_cached_model,
) -> CacheKey:
    """Add the vectors of one Colab run to the cache under their own key; return that key.

    Refused when the run used another revision of the model than this machine's cache holds:
    the query vectors made here would come from other weights.
    """
    with np.load(vectors_path, allow_pickle=False) as stored:
        model_name = str(stored["model_name"])
        revision = str(stored["revision"])
        text_format = str(stored["text_format"])
        hashes = [str(text_hash) for text_hash in stored["hashes"]]
        vectors = stored["vectors"]
        embedded_seconds = float(stored["embedded_seconds"])
        embedded_count = int(stored["embedded_count"])
    local_revision = describe_model(model_name)[0]
    if revision != local_revision:
        raise ValueError(
            f"{vectors_path}: {model_name} revision {revision} is not the cached {local_revision}"
        )
    if text_format not in TEXT_FORMATS:
        raise ValueError(f"{vectors_path}: unknown text format {text_format!r}")
    if len(hashes) == 0:
        raise BadVectorError(f"{vectors_path} holds no vectors")
    check_vectors(vectors, len(hashes), vectors.shape[1], model_name)
    key = CacheKey(model_name, revision, f"chunks-{text_format}", make_imported_settings(label))
    cache = read_vector_cache(cache_dir, key)
    for text_hash, vector in zip(hashes, vectors.tolist(), strict=True):
        cache.vectors_by_hash[text_hash] = vector
    # The Colab file holds the whole run, also the parts imported before: its totals replace ours.
    cache.embedded_seconds = embedded_seconds
    cache.embedded_count = embedded_count
    write_vector_cache(cache_dir, cache)
    return key


def parse_arguments() -> argparse.Namespace:
    """Read the command line: "export" or "import"."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help="write the chunk texts for Colab")
    export.add_argument("--pairs", type=Path, required=True)
    export.add_argument("--format", default="header", choices=TEXT_FORMATS)
    export.add_argument("--models", nargs="+", default=list(DEFAULT_MODELS))
    export.add_argument("--out", type=Path, help="default: data/colab/{pairs file}_{format}.json")
    load = commands.add_parser("import", help="add the vectors of Colab runs to the cache")
    load.add_argument("vectors", type=Path, nargs="+", help=".npz files of colab_embed_chunks.py")
    load.add_argument("--label", required=True, help='where they were made, such as "colab-t4"')
    load.add_argument("--cache-dir", type=Path, default=CACHE_DIR)
    return parser.parse_args()


def main() -> None:
    """Command-line entry."""
    arguments = parse_arguments()
    config.configure_logging()
    if arguments.command == "export":
        out_path = arguments.out
        if out_path is None:
            out_path = EXPORT_DIR / f"{arguments.pairs.stem}_{arguments.format}.json"
        count = export_texts(arguments.pairs, arguments.format, arguments.models, out_path)
        print(f"{count} texts written to {out_path}")
        return
    for vectors_path in arguments.vectors:
        key = import_vectors(vectors_path, arguments.label, arguments.cache_dir)
        print(f"{vectors_path}: imported as {key.model_name}, {key.kind}, {key.settings}")


if __name__ == "__main__":
    main()
