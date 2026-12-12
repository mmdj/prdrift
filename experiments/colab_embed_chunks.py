"""Embed exported chunk texts with a local model on a Colab GPU; a stopped run goes on later.

Runs on Google Colab, not in this repository's environment: it imports nothing of PRDrift, only
sentence-transformers and NumPy, which Colab has. Copy it and the texts file that
experiments/colab_vectors.py exported to Google Drive, then in a Colab cell (GPU runtime):

    !python colab_embed_chunks.py --texts /content/drive/MyDrive/prdrift/texts.json \
        --model BAAI/bge-m3 --out /content/drive/MyDrive/prdrift/bge-m3.npz

The model is run as code_retrieval.py runs it on the CPU: the revision the texts file names,
float32 numbers, at most 8192 tokens a text, unit vectors, no prefix before a chunk. Vectors are
saved every 100 texts, written beside the old file and then put in its place, so a Colab session
that drops keeps all but the last part; the same command embeds only the texts still missing.
Bring the .npz file back and load it with "colab_vectors.py import".
"""

import argparse
import json
import logging
import os
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

SAVE_EVERY_TEXTS = 100
NUMBER_FORMAT = "float32"
MAX_SEQUENCE_TOKENS = 8192
# Long chunks (up to 8192 tokens) in one batch can run a 16 GB T4 out of memory.
DEFAULT_BATCH_SIZE = 8

Encode = Callable[[list[str]], Any]


def read_saved_vectors(out_path: Path) -> tuple[dict[str, list[float]], float, int]:
    """Return the vectors saved by an earlier run by text hash, their seconds and count."""
    if not out_path.exists():
        return {}, 0.0, 0
    with np.load(out_path, allow_pickle=False) as stored:
        hashes = [str(text_hash) for text_hash in stored["hashes"]]
        vectors = stored["vectors"].tolist()
        return (
            dict(zip(hashes, vectors, strict=True)),
            float(stored["embedded_seconds"]),
            int(stored["embedded_count"]),
        )


def save_vectors(
    out_path: Path,
    run_info: dict[str, str],
    vectors_by_hash: dict[str, list[float]],
    embedded_seconds: float,
    embedded_count: int,
) -> None:
    """Write every vector so far; the old file is replaced in one step, never left broken."""
    temporary_path = out_path.with_name(f"{out_path.stem}.partial.npz")
    np.savez(
        temporary_path,
        model_name=np.array(run_info["model_name"]),
        revision=np.array(run_info["revision"]),
        text_format=np.array(run_info["text_format"]),
        device=np.array(run_info["device"]),
        hashes=np.array(list(vectors_by_hash)),
        vectors=np.array(list(vectors_by_hash.values()), dtype=np.float64),
        embedded_seconds=np.array(embedded_seconds),
        embedded_count=np.array(embedded_count),
    )
    os.replace(temporary_path, out_path)


def embed_missing_texts(
    texts: Sequence[dict[str, str]],
    encode: Encode,
    out_path: Path,
    run_info: dict[str, str],
) -> int:
    """Embed the texts that have no saved vector yet, saving every 100; return how many it embedded."""
    vectors_by_hash, embedded_seconds, embedded_count = read_saved_vectors(out_path)
    missing = [entry for entry in texts if entry["hash"] not in vectors_by_hash]
    logger.info("%d of %d texts already saved", len(texts) - len(missing), len(texts))
    for start in range(0, len(missing), SAVE_EVERY_TEXTS):
        part = missing[start : start + SAVE_EVERY_TEXTS]
        started = time.perf_counter()
        rows = encode([entry["text"] for entry in part])
        embedded_seconds += time.perf_counter() - started
        embedded_count += len(part)
        for entry, row in zip(part, np.asarray(rows).tolist(), strict=True):
            vectors_by_hash[entry["hash"]] = row
        save_vectors(out_path, run_info, vectors_by_hash, embedded_seconds, embedded_count)
        logger.info("%d of %d saved", start + len(part), len(missing))
    return len(missing)


def load_encoder(model_name: str, revision: str, batch_size: int) -> tuple[Encode, str]:
    """Return an encode function of the model on the GPU, and the GPU's name."""
    import torch
    from sentence_transformers import SentenceTransformer

    if not torch.cuda.is_available():
        raise SystemExit("no GPU: choose Runtime -> Change runtime type -> T4 GPU")
    model = SentenceTransformer(
        model_name, device="cuda", revision=revision, model_kwargs={"dtype": NUMBER_FORMAT}
    )
    if model.max_seq_length is None or model.max_seq_length > MAX_SEQUENCE_TOKENS:
        model.max_seq_length = MAX_SEQUENCE_TOKENS

    def encode(texts: list[str]) -> Any:
        return model.encode(
            texts,
            batch_size=batch_size,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )

    return encode, torch.cuda.get_device_name(0)


def parse_arguments() -> argparse.Namespace:
    """Read the command line."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--texts", type=Path, required=True, help="file from colab_vectors export")
    parser.add_argument("--model", required=True, help="a model the texts file names")
    parser.add_argument("--out", type=Path, required=True, help=".npz file, on Google Drive")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    return parser.parse_args()


def main() -> None:
    """Command-line entry: embed every missing text of the file with one model."""
    arguments = parse_arguments()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    exported = json.loads(arguments.texts.read_text(encoding="utf-8"))
    revisions: dict[str, str] = exported["models"]
    if arguments.model not in revisions:
        raise SystemExit(f"{arguments.model} is not in {arguments.texts}: {', '.join(revisions)}")
    revision = revisions[arguments.model]
    encode, device_name = load_encoder(arguments.model, revision, arguments.batch_size)
    run_info = {
        "model_name": arguments.model,
        "revision": revision,
        "text_format": exported["text_format"],
        "device": device_name,
    }
    count = embed_missing_texts(exported["texts"], encode, arguments.out, run_info)
    print(f"Embedded {count} texts on {device_name}; all saved in {arguments.out}")


if __name__ == "__main__":
    main()
