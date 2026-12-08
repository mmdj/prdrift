"""Tests for the embedding model comparison: scoring, failure rows and repeatability, with fakes."""

import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from experiments.embedding_models import (
    ModelResult,
    RequirementPair,
    describe_error,
    describe_hardware,
    format_report,
    make_report_path,
    measure_distractor_gap,
    measure_model,
    measure_models,
    read_pairs,
    score_model,
    score_retrieval,
    seed_torch,
)
from prdrift.adapters.retrieval.sentence_transformers_embedder import TextEncoder
from tests.fakes import FakeEmbedder

REAL_PAIRS_PATH = Path("experiments/data/embedding_pairs.json")


class HashTextEncoder(TextEncoder):
    """Stands in for a SentenceTransformer: the deterministic FakeEmbedder vectors as NumPy rows."""

    def __init__(self) -> None:
        self.fake_embedder = FakeEmbedder(vector_size=8)

    def encode(
        self,
        inputs: Sequence[str],
        *,
        normalize_embeddings: bool,
        convert_to_numpy: bool,
        show_progress_bar: bool,
    ) -> NDArray[np.float32]:
        return np.array(self.fake_embedder.embed(list(inputs)), dtype=np.float32)

    def get_embedding_dimension(self) -> int | None:
        return 8


def load_hash_encoder(model_name: str) -> TextEncoder:
    return HashTextEncoder()


def describe_fake_model(model_name: str) -> tuple[str, float]:
    return "abc123", 12.5


def skip_download(model_name: str) -> None:
    """Stands in for the real download: every model is "already in the cache"."""


def make_pair(number: int) -> RequirementPair:
    return RequirementPair(
        id=f"R{number:02}",
        source="test",
        he=f"hebrew {number}",
        en=f"english {number}",
        ru=f"russian {number}",
        distractor_he=f"hebrew near miss {number}",
        distractor_en=f"english near miss {number}",
        distractor_ru=f"russian near miss {number}",
    )


def write_pairs_file(tmp_path: Path, pairs: list[dict[str, str]]) -> Path:
    path = tmp_path / "pairs.json"
    path.write_text(json.dumps({"pairs": pairs}), encoding="utf-8")
    return path


def test_the_real_pairs_file_has_at_least_30_complete_pairs():
    pairs = read_pairs(REAL_PAIRS_PATH)

    assert len(pairs) >= 30
    assert len({pair.id for pair in pairs}) == len(pairs)


def test_read_pairs_rejects_a_duplicate_id(tmp_path):
    pair = make_pair(1)._asdict()
    path = write_pairs_file(tmp_path, [pair, pair])

    with pytest.raises(ValueError, match="R01"):
        read_pairs(path)


def test_read_pairs_rejects_a_blank_field_and_names_it(tmp_path):
    pair = make_pair(1)._asdict()
    pair["he"] = "  "
    path = write_pairs_file(tmp_path, [pair])

    with pytest.raises(ValueError, match="R01.*he"):
        read_pairs(path)


def test_read_pairs_rejects_a_missing_field(tmp_path):
    pair = make_pair(1)._asdict()
    del pair["ru"]
    path = write_pairs_file(tmp_path, [pair])

    with pytest.raises(ValueError, match="ru"):
        read_pairs(path)


def test_read_pairs_rejects_a_file_without_a_pairs_list(tmp_path):
    path = tmp_path / "pairs.json"
    path.write_text(json.dumps({"items": []}), encoding="utf-8")

    with pytest.raises(TypeError, match='"pairs" list'):
        read_pairs(path)


def test_read_pairs_rejects_a_pair_that_is_not_an_object(tmp_path):
    path = write_pairs_file(tmp_path, [make_pair(1)._asdict(), "R02"])  # type: ignore[list-item]

    with pytest.raises(TypeError, match="pair number 2"):
        read_pairs(path)


def test_read_pairs_rejects_an_empty_file(tmp_path):
    path = write_pairs_file(tmp_path, [])

    with pytest.raises(ValueError, match="no pairs"):
        read_pairs(path)


def test_retrieval_is_perfect_when_every_true_candidate_is_the_closest():
    queries = [[1.0, 0.0], [0.0, 1.0]]
    candidates = [[0.9, 0.1], [0.1, 0.9]]

    score = score_retrieval(queries, candidates, true_indexes=[0, 1])

    assert score.top1 == 1.0
    assert score.mrr == 1.0


def test_a_true_candidate_in_second_place_gives_half_a_point_of_mrr():
    queries = [[1.0, 0.0]]
    # Ranking: index 1 (same direction), index 2 (45 degrees), index 0 (90 degrees).
    candidates = [[0.0, 1.0], [1.0, 0.0], [0.7, 0.7]]

    score = score_retrieval(queries, candidates, true_indexes=[2])

    assert score.top1 == 0.0
    assert score.mrr == 0.5


def test_retrieval_with_no_queries_is_an_error():
    with pytest.raises(ValueError, match="no queries"):
        score_retrieval([], [[1.0, 0.0]], true_indexes=[])


def test_distractor_gap_is_positive_when_the_true_pair_is_closer():
    anchors = [[1.0, 0.0]]
    true_vectors = [[0.9, 0.1]]
    distractors = [[0.0, 1.0]]

    gap = measure_distractor_gap(anchors, true_vectors, distractors)

    assert gap.mean_gap > 0.9
    assert gap.distractor_wins == 0


def test_a_distractor_at_least_as_close_as_the_true_pair_counts_as_a_win():
    anchors = [[1.0, 0.0], [1.0, 0.0]]
    true_vectors = [[0.0, 1.0], [1.0, 0.0]]
    distractors = [[1.0, 0.0], [1.0, 0.0]]  # beats the first, ties the second

    gap = measure_distractor_gap(anchors, true_vectors, distractors)

    assert gap.distractor_wins == 2
    assert gap.mean_gap == pytest.approx(-0.5)


def test_score_model_reports_every_language_direction_and_gap():
    pairs = [make_pair(number) for number in range(1, 4)]
    embedder = FakeEmbedder()

    retrieval, gaps = score_model(pairs, embedder)

    assert set(retrieval) == {"en->he", "en->ru", "he->en", "he->ru"}
    assert set(gaps) == {"he", "en", "ru"}


def test_score_model_embeds_every_text_of_every_pair_in_one_call():
    pairs = [make_pair(number) for number in range(1, 4)]
    embedder = FakeEmbedder()

    score_model(pairs, embedder)

    assert len(embedder.calls) == 1
    assert len(embedder.calls[0]) == 6 * 3
    assert "hebrew near miss 2" in embedder.calls[0]


def test_a_near_miss_closer_than_the_true_line_lowers_retrieval():
    # In the Hebrew pool the distractor of line 0 points exactly where the English query points.
    class NearMissEmbedder(FakeEmbedder):
        def embed(self, texts):
            vectors = super().embed(texts)
            english_query = vectors[texts.index("english 1")]
            vectors[texts.index("hebrew near miss 1")] = list(english_query)
            return vectors

    pairs = [make_pair(number) for number in range(1, 4)]

    retrieval, gaps = score_model(pairs, NearMissEmbedder())

    assert retrieval["en->he"].top1 < 1.0
    assert gaps["he"].distractor_wins >= 1


def test_a_model_that_fails_to_load_is_a_not_measured_row_and_the_others_still_run():
    def load_or_fail(model_name: str) -> TextEncoder:
        if model_name == "broken/model":
            raise OSError("broken/model is not a valid model identifier\nsecond line")
        return HashTextEncoder()

    pairs = [make_pair(number) for number in range(1, 4)]

    results = measure_models(
        ["good/model", "broken/model", "other/model"],
        pairs,
        load_model=load_or_fail,
        describe_model=describe_fake_model,
        download=skip_download,
    )

    assert [result.model_name for result in results] == [
        "good/model",
        "broken/model",
        "other/model",
    ]
    assert results[0].error is None
    assert results[1].error == "OSError: broken/model is not a valid model identifier"
    assert results[2].error is None


def test_a_failed_download_is_the_reason_in_the_row_and_the_model_is_not_loaded():
    class RepositoryNotFoundError(Exception):
        """Same name as the huggingface_hub error for a model that does not exist."""

    def download_or_fail(model_name: str) -> None:
        if model_name == "typo/model":
            raise RepositoryNotFoundError("404 Client Error: repository not found")

    loaded_model_names = []

    def load_and_record(model_name: str) -> TextEncoder:
        loaded_model_names.append(model_name)
        return HashTextEncoder()

    pairs = [make_pair(number) for number in range(1, 3)]

    results = measure_models(
        ["typo/model", "good/model"],
        pairs,
        load_model=load_and_record,
        describe_model=describe_fake_model,
        download=download_or_fail,
    )

    assert results[0].error == "RepositoryNotFoundError: 404 Client Error: repository not found"
    assert results[1].error is None
    assert loaded_model_names == ["good/model"]


def test_an_error_without_a_message_is_described_by_its_type():
    assert describe_error(MemoryError()) == "MemoryError"


def test_a_failed_model_shows_as_not_measured_with_its_reason():
    failed = ModelResult.not_measured("broken/model", "OSError: no such model")

    report = format_report([failed], hardware="test CPU", date="2026-12-02", pair_count=2)

    assert "| broken/model | not measured: OSError: no such model |" in report


def test_the_same_input_gives_the_same_scores_on_a_second_run():
    pairs = [make_pair(number) for number in range(1, 6)]

    first = measure_model("some/model", pairs, load_hash_encoder, describe_fake_model)
    second = measure_model("some/model", pairs, load_hash_encoder, describe_fake_model)

    assert first.retrieval == second.retrieval
    assert first.gaps == second.gaps


def test_a_measured_model_carries_its_revision_and_size():
    pairs = [make_pair(number) for number in range(1, 3)]

    result = measure_model("some/model", pairs, load_hash_encoder, describe_fake_model)

    assert result.revision == "abc123"
    assert result.size_mb == 12.5
    assert result.texts_per_second is not None
    assert result.texts_per_second > 0


def test_the_report_has_the_date_hardware_and_one_row_per_model():
    pairs = [make_pair(number) for number in range(1, 3)]
    measured = measure_model("some/model", pairs, load_hash_encoder, describe_fake_model)
    failed = ModelResult.not_measured("broken/model", "OSError: gone")

    report = format_report(
        [measured, failed], hardware="test CPU", date="2026-12-02", pair_count=len(pairs)
    )

    assert "2026-12-02" in report
    assert "test CPU" in report
    assert "| some/model | abc123 |" in report
    assert report.count("| broken/model |") == 1
    assert "(0/2)" in report or "(1/2)" in report or "(2/2)" in report


def test_two_runs_on_the_same_day_get_two_report_files():
    morning = make_report_path(datetime(2026, 12, 2, 9, 0, 0, tzinfo=UTC))
    evening = make_report_path(datetime(2026, 12, 2, 18, 30, 5, tzinfo=UTC))

    assert morning != evening
    assert evening.name == "embedding_models_20261202T183005Z.md"


def test_without_pytorch_the_run_stops_with_the_install_command(monkeypatch):
    # None in sys.modules makes "import torch" raise ImportError.
    monkeypatch.setitem(sys.modules, "torch", None)

    with pytest.raises(SystemExit, match="uv sync --extra embeddings"):
        seed_torch()


def test_describe_hardware_names_the_cpu_count():
    assert "logical CPUs" in describe_hardware()


def test_the_cloudflare_model_is_measured_without_a_download_or_a_local_load():
    pairs = [make_pair(number) for number in range(3)]
    remote_embedder = FakeEmbedder(
        model_name="cloudflare:@cf/baai/bge-m3", model_revision="cloudflare-2026-12"
    )

    def fail(_name):
        raise AssertionError("a local step was called for the Cloudflare model")

    [result] = measure_models(
        ["cloudflare:@cf/baai/bge-m3"],
        pairs,
        load_model=fail,
        describe_model=fail,
        download=fail,
        make_remote_embedder=lambda: remote_embedder,
    )

    assert result.error is None
    assert (result.model_name, result.revision) == (
        "cloudflare:@cf/baai/bge-m3",
        "cloudflare-2026-12",
    )
    assert (result.size_mb, result.load_seconds) == (None, None)
    assert result.retrieval is not None
    row = format_report([result], "test CPU", "2026-12-07", len(pairs)).splitlines()[-1]
    assert row.startswith("| cloudflare:@cf/baai/bge-m3 | cloudflare-2026-12 | - | - | ")


def test_a_cloudflare_model_without_its_keys_is_a_not_measured_row():
    def make_embedder_without_keys():
        raise ValueError("PRDRIFT_CLOUDFLARE_API_TOKEN is not set")

    [result] = measure_models(
        ["cloudflare:@cf/baai/bge-m3"],
        [make_pair(0)],
        make_remote_embedder=make_embedder_without_keys,
    )

    assert result.error == "ValueError: PRDRIFT_CLOUDFLARE_API_TOKEN is not set"
