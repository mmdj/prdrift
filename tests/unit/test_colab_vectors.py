"""Tests for chunk embedding on a Colab GPU: export, the Colab script's resume, import and use."""

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from experiments.code_retrieval import (
    CacheKey,
    embed_with_cache,
    hash_text,
    make_imported_settings,
    open_local_model,
    read_vector_cache,
)
from experiments.colab_embed_chunks import (
    SAVE_EVERY_TEXTS,
    embed_missing_texts,
    read_saved_vectors,
    save_vectors,
)
from experiments.colab_vectors import export_texts, import_vectors
from prdrift.application.embedder import BadVectorError
from prdrift.domain.snapshot import compute_sha256

RUN_INFO = {
    "model_name": "org/model",
    "revision": "rev-1",
    "text_format": "header",
    "device": "Tesla T4",
}


def describe_model(_name: str) -> tuple[str, float]:
    return "rev-1", 1.0


def make_entries(count: int) -> list[dict[str, str]]:
    texts = [f"text {number}" for number in range(count)]
    return [{"hash": hash_text(text), "text": text} for text in texts]


class CountingEncoder:
    """Gives every text a fixed unit vector and records how many texts each call got."""

    def __init__(self) -> None:
        self.call_sizes: list[int] = []

    def __call__(self, texts: list[str]) -> Any:
        self.call_sizes.append(len(texts))
        return np.tile([0.6, 0.8], (len(texts), 1))


def test_the_colab_script_saves_in_parts_and_a_rerun_embeds_only_the_rest(
    tmp_path: Path,
) -> None:
    out_path = tmp_path / "model.npz"
    first_entries = make_entries(SAVE_EVERY_TEXTS + 30)
    encoder = CountingEncoder()

    first_count = embed_missing_texts(first_entries, encoder, out_path, RUN_INFO)
    # A session that dropped and came back with the same file and five more texts.
    second_count = embed_missing_texts(
        make_entries(SAVE_EVERY_TEXTS + 35), encoder, out_path, RUN_INFO
    )

    assert first_count == SAVE_EVERY_TEXTS + 30
    assert second_count == 5
    assert encoder.call_sizes == [SAVE_EVERY_TEXTS, 30, 5]
    vectors_by_hash, _seconds, embedded_count = read_saved_vectors(out_path)
    assert len(vectors_by_hash) == SAVE_EVERY_TEXTS + 35
    assert embedded_count == SAVE_EVERY_TEXTS + 35
    with np.load(out_path, allow_pickle=False) as stored:
        assert str(stored["device"]) == "Tesla T4"
    assert not out_path.with_name("model.partial.npz").exists()


def make_frozen_pairs(tmp_path: Path) -> Path:
    """Return a held-out pairs file over a frozen copy with two functions."""
    folder = tmp_path / "copy"
    (folder / "pkg").mkdir(parents=True)
    source = "def alpha():\n    return 1\n\n\ndef beta():\n    return 2\n"
    (folder / "pkg" / "core.py").write_text(source, encoding="utf-8")
    hashes = {"pkg/core.py": compute_sha256((folder / "pkg" / "core.py").read_bytes())}
    pairs = {
        "repositories": {"local/demo": {"local_folder": folder.as_posix(), "files": hashes}},
        "items": [
            {
                "id": "B01",
                "repository": "local/demo",
                "commit": "frozen-1",
                "path": "pkg/core.py",
                "symbol": "alpha",
                "en": "x",
                "he": "y",
            }
        ],
    }
    pairs_path = tmp_path / "pairs.json"
    pairs_path.write_text(json.dumps(pairs), encoding="utf-8")
    return pairs_path


def test_export_writes_each_header_text_once_with_its_hash_and_the_model_revisions(
    tmp_path: Path,
) -> None:
    out_path = tmp_path / "colab" / "texts.json"

    count = export_texts(
        make_frozen_pairs(tmp_path), "header", ["org/model"], out_path, describe_model
    )

    exported = json.loads(out_path.read_text(encoding="utf-8"))
    assert count == 2
    assert exported["models"] == {"org/model": "rev-1"}
    assert exported["texts"][0]["text"].startswith("pkg/core.py :: alpha\n")
    assert all(entry["hash"] == hash_text(entry["text"]) for entry in exported["texts"])


def write_colab_file(path: Path, vectors: Any, revision: str = "rev-1") -> list[str]:
    hashes = [hash_text(f"text {number}") for number in range(len(vectors))]
    run_info = dict(RUN_INFO, revision=revision)
    vectors_by_hash = dict(zip(hashes, np.asarray(vectors).tolist(), strict=True))
    save_vectors(path, run_info, vectors_by_hash, embedded_seconds=2.0, embedded_count=len(hashes))
    return hashes


def test_import_files_the_vectors_under_their_own_key_with_the_gpu_seconds(
    tmp_path: Path,
) -> None:
    hashes = write_colab_file(tmp_path / "run.npz", [[0.6, 0.8], [1.0, 0.0]])

    key = import_vectors(tmp_path / "run.npz", "colab-t4", tmp_path / "cache", describe_model)

    assert key == CacheKey(
        "org/model", "rev-1", "chunks-header", make_imported_settings("colab-t4")
    )
    cache = read_vector_cache(tmp_path / "cache", key)
    assert set(cache.vectors_by_hash) == set(hashes)
    assert cache.seconds_per_text == 1.0


def test_import_refuses_another_revision_and_broken_vectors(tmp_path: Path) -> None:
    write_colab_file(tmp_path / "old.npz", [[0.6, 0.8]], revision="rev-0")
    write_colab_file(tmp_path / "nan.npz", [[float("nan"), 0.8]])

    with pytest.raises(ValueError, match="revision rev-0 is not the cached rev-1"):
        import_vectors(tmp_path / "old.npz", "colab-t4", tmp_path / "cache", describe_model)
    with pytest.raises(BadVectorError):
        import_vectors(tmp_path / "nan.npz", "colab-t4", tmp_path / "cache", describe_model)


def test_imported_chunks_are_read_without_the_model_and_a_missing_one_is_refused(
    tmp_path: Path,
) -> None:
    hashes = write_colab_file(tmp_path / "run.npz", [[0.6, 0.8], [1.0, 0.0]])
    import_vectors(tmp_path / "run.npz", "colab-t4", tmp_path / "cache", describe_model)
    loads: list[str] = []

    def load_model(name: str) -> Any:
        loads.append(name)
        raise AssertionError("the model must not be loaded")

    source = open_local_model(
        "org/model",
        download=lambda _name: None,
        load_model=load_model,
        describe_model=describe_model,
        imported_chunk_vectors="colab-t4",
    )
    key = CacheKey(source.model_name, source.revision, "chunks-header", source.chunk_settings or "")

    embedded = embed_with_cache(
        ["text 0", "text 1"], source.passage_embedder, key, tmp_path / "cache"
    )

    assert len(hashes) == 2
    assert embedded.vectors == [[0.6, 0.8], [1.0, 0.0]]
    assert embedded.seconds_per_text == 1.0
    assert loads == []
    with pytest.raises(ValueError, match="1 chunk texts are not in the vectors imported"):
        embed_with_cache(["text 2"], source.passage_embedder, key, tmp_path / "cache")
