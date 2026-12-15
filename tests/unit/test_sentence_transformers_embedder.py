"""Tests for the local Hugging Face embedder: a fake model stands in for sentence-transformers.

The last test loads the real default model. It is marked "real_model" and runs only with
"uv run pytest -m real_model" (about 40 seconds), on a machine with the optional "embeddings" group.
"""

import math
import sys
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import numpy as np
import pytest
from numpy.typing import NDArray

from prdrift.adapters.retrieval.sentence_transformers_embedder import (
    LoadedModel,
    SentenceTransformersEmbedder,
    TextEncoder,
    load_sentence_transformer,
)
from prdrift.application.embedder import (
    BadVectorError,
    EmbeddingsNotInstalledError,
    VectorSizeError,
    cosine_similarity,
)

# Test texts in Hebrew and Russian are written with escapes: no Cyrillic or Hebrew letters in code.
HEBREW_PRICE_CAP = "\u05d4\u05de\u05d7\u05d9\u05e8 \u05de\u05d5\u05d2\u05d1\u05dc \u05dc-1000"
RUSSIAN_PRICE_CAP = "\u0426\u0435\u043d\u0430 \u043d\u0435 \u0432\u044b\u0448\u0435 1000"
EMOJI_TEXT = "Ship it \U0001f680"


class FakeTextEncoder(TextEncoder):
    """Stands in for a SentenceTransformer: one fixed unit vector per text, every call recorded."""

    def __init__(self, vector_size: int = 4) -> None:
        self.vector_size = vector_size
        self.encoded_batches: list[list[str]] = []

    def encode(
        self,
        inputs: Sequence[str],
        *,
        normalize_embeddings: bool,
        convert_to_numpy: bool,
        show_progress_bar: bool,
    ) -> NDArray[np.float32]:
        self.encoded_batches.append(list(inputs))
        rows = []
        for text in inputs:
            # A different direction per text length, so every text gets its own vector.
            row = np.zeros(self.vector_size, dtype=np.float32)
            row[len(text) % self.vector_size] = 1.0
            rows.append(row)
        return np.array(rows, dtype=np.float32).reshape(len(inputs), self.vector_size)

    def get_embedding_dimension(self) -> int | None:
        return self.vector_size


class ModelLoaderSpy:
    """Counts how often the embedder loads its model and remembers the model names asked for."""

    def __init__(self, encoder: FakeTextEncoder, revision: str | None = "fake-revision") -> None:
        self.encoder = encoder
        self.revision = revision
        self.loaded_model_names: list[str] = []

    def __call__(self, model_name: str) -> LoadedModel:
        self.loaded_model_names.append(model_name)
        return LoadedModel(self.encoder, self.revision)


def make_embedder(
    model_name: str = "sentence-transformers/fake-model", text_role: str = "query"
) -> tuple[SentenceTransformersEmbedder, ModelLoaderSpy]:
    loader = ModelLoaderSpy(FakeTextEncoder())
    embedder = SentenceTransformersEmbedder(
        model_name=model_name,
        text_role=text_role,  # type: ignore[arg-type]
        load_model=loader,
    )
    return embedder, loader


def test_empty_input_gives_an_empty_list_and_does_not_load_the_model():
    embedder, loader = make_embedder()

    assert embedder.embed([]) == []
    assert loader.loaded_model_names == []


def test_creating_the_embedder_does_not_load_the_model():
    _, loader = make_embedder()

    assert loader.loaded_model_names == []


def test_the_model_is_loaded_once_for_several_calls():
    embedder, loader = make_embedder()

    embedder.embed(["first"])
    embedder.embed(["second"])

    assert loader.loaded_model_names == ["sentence-transformers/fake-model"]


def test_duplicate_texts_are_encoded_once_and_the_result_keeps_input_order():
    embedder, loader = make_embedder()

    vectors = embedder.embed(["ab", "abc", "ab", "a", "abc"])

    assert loader.encoder.encoded_batches == [["ab", "abc", "a"]]
    assert len(vectors) == 5
    assert vectors[0] == vectors[2]
    assert vectors[1] == vectors[4]
    assert vectors[0] != vectors[1]
    assert vectors[3] == embedder.embed(["a"])[0]


def test_vectors_are_plain_float_lists_of_the_model_size():
    embedder, _ = make_embedder()

    vectors = embedder.embed(["one"])

    assert len(vectors[0]) == embedder.vector_size == 4
    assert all(type(number) is float for number in vectors[0])


def test_hebrew_cyrillic_and_emoji_text_reach_the_model_unchanged():
    embedder, loader = make_embedder()

    vectors = embedder.embed([HEBREW_PRICE_CAP, RUSSIAN_PRICE_CAP, EMOJI_TEXT])

    assert loader.encoder.encoded_batches == [[HEBREW_PRICE_CAP, RUSSIAN_PRICE_CAP, EMOJI_TEXT]]
    assert len(vectors) == 3


@pytest.mark.parametrize("blank_text", ["", "   ", "\n\t "])
def test_a_blank_text_gets_a_zero_vector_without_asking_the_model(blank_text):
    embedder, loader = make_embedder()

    vectors = embedder.embed(["price cap", blank_text])

    assert loader.encoder.encoded_batches == [["price cap"]]
    assert vectors[1] == [0.0, 0.0, 0.0, 0.0]
    assert cosine_similarity(vectors[0], vectors[1]) == 0.0


def test_only_blank_texts_are_not_sent_to_the_model():
    embedder, loader = make_embedder()

    vectors = embedder.embed(["  ", ""])

    assert vectors == [[0.0, 0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 0.0]]
    assert loader.encoder.encoded_batches == []


def test_zero_vectors_of_two_blank_texts_are_separate_lists():
    embedder, _ = make_embedder()

    vectors = embedder.embed(["", " "])
    vectors[0][0] = 5.0

    assert vectors[1][0] == 0.0


def test_an_e5_model_gets_the_query_prefix_from_the_adapter():
    embedder, loader = make_embedder("intfloat/multilingual-e5-small", text_role="query")

    embedder.embed(["price cap"])

    assert loader.encoder.encoded_batches == [["query: price cap"]]


def test_an_e5_model_gets_the_passage_prefix_for_searched_texts():
    embedder, loader = make_embedder("intfloat/multilingual-e5-small", text_role="passage")

    embedder.embed(["def apply_price_cap(): ..."])

    assert loader.encoder.encoded_batches == [["passage: def apply_price_cap(): ..."]]


def test_other_models_get_no_prefix():
    embedder, loader = make_embedder("BAAI/bge-m3", text_role="passage")

    embedder.embed(["price cap"])

    assert loader.encoder.encoded_batches == [["price cap"]]


def test_an_unknown_text_role_is_rejected_at_once():
    with pytest.raises(ValueError, match="'question'"):
        make_embedder(text_role="question")


def test_the_model_name_comes_from_config_by_default(monkeypatch):
    from prdrift import config

    monkeypatch.setattr(config, "EMBEDDING_MODEL", "intfloat/multilingual-e5-small")
    loader = ModelLoaderSpy(FakeTextEncoder())

    embedder = SentenceTransformersEmbedder(load_model=loader)
    embedder.embed(["x"])

    assert embedder.model_name == "intfloat/multilingual-e5-small"
    assert loader.loaded_model_names == ["intfloat/multilingual-e5-small"]


@pytest.mark.parametrize("text_role", ["query", "passage"])
def test_the_default_model_needs_no_prefix(monkeypatch, text_role):
    # The default (ADR-0022) is not an E5 model: texts must reach it unchanged in both roles.
    from prdrift import config

    monkeypatch.setattr(config, "EMBEDDING_MODEL", config.DEFAULT_EMBEDDING_MODEL)
    loader = ModelLoaderSpy(FakeTextEncoder())

    embedder = SentenceTransformersEmbedder(text_role=text_role, load_model=loader)
    embedder.embed(["price cap"])

    assert loader.loaded_model_names == ["BAAI/bge-m3"]
    assert loader.encoder.encoded_batches == [["price cap"]]


def test_a_model_without_a_known_size_is_a_clear_error():
    encoder = FakeTextEncoder()
    encoder.get_embedding_dimension = lambda: None  # type: ignore[method-assign]
    embedder = SentenceTransformersEmbedder(
        model_name="some/model",
        load_model=ModelLoaderSpy(encoder),
    )

    with pytest.raises(ValueError, match="some/model"):
        _ = embedder.vector_size


def test_a_missing_package_names_the_install_command(monkeypatch):
    # None in sys.modules makes "import sentence_transformers" raise ImportError.
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)

    with pytest.raises(EmbeddingsNotInstalledError, match="uv sync --extra embeddings"):
        load_sentence_transformer("any/model")


def test_the_install_message_is_one_line(monkeypatch):
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)

    with pytest.raises(EmbeddingsNotInstalledError) as error_info:
        load_sentence_transformer("any/model")

    assert "\n" not in str(error_info.value)


class BrokenTextEncoder(FakeTextEncoder):
    """Returns the given rows whatever the texts are, as a broken model would."""

    def __init__(self, rows: list[list[float]]) -> None:
        super().__init__(vector_size=4)
        self.rows = rows

    def encode(
        self,
        inputs: Sequence[str],
        *,
        normalize_embeddings: bool,
        convert_to_numpy: bool,
        show_progress_bar: bool,
    ) -> NDArray[np.float32]:
        return np.array(self.rows, dtype=np.float32)


@pytest.mark.parametrize(
    ("rows", "error_type"),
    [
        ([], BadVectorError),
        ([[1.0, 0.0, 0.0, 0.0]] * 2, BadVectorError),
        ([[1.0, 0.0, 0.0]], VectorSizeError),
        ([[math.nan, 0.0, 0.0, 0.0]], BadVectorError),
        ([[math.inf, 0.0, 0.0, 0.0]], BadVectorError),
    ],
    ids=["no row", "too many rows", "short row", "NaN", "Inf"],
)
def test_a_broken_model_answer_is_an_error_that_names_the_model(rows, error_type):
    embedder = SentenceTransformersEmbedder(
        model_name="broken/model",
        load_model=ModelLoaderSpy(BrokenTextEncoder(rows)),
    )

    with pytest.raises(error_type, match="broken/model"):
        embedder.embed(["one text"])


def test_asking_for_the_revision_does_not_load_the_model():
    loader = ModelLoaderSpy(FakeTextEncoder(), revision="loaded-revision")
    embedder = SentenceTransformersEmbedder(
        model_name="any/model", load_model=loader, find_revision=lambda _name: "current-revision"
    )

    assert embedder.model_revision == "current-revision"
    assert loader.loaded_model_names == []

    # New weights can come out between the question and the load: the loaded ones count.
    embedder.embed(["one text"])
    assert embedder.model_revision == "loaded-revision"


def test_the_revision_without_the_package_names_the_install_command(monkeypatch):
    monkeypatch.setitem(sys.modules, "huggingface_hub", None)

    with pytest.raises(EmbeddingsNotInstalledError, match="uv sync --extra embeddings"):
        _ = SentenceTransformersEmbedder(model_name="any/model").model_revision


def test_a_model_without_a_revision_embeds_but_its_revision_is_an_error():
    embedder = SentenceTransformersEmbedder(
        model_name="C:/models/my-model",
        load_model=ModelLoaderSpy(FakeTextEncoder(), revision=None),
    )

    assert len(embedder.embed(["one text"])) == 1
    with pytest.raises(ValueError, match="my-model has no known revision"):
        _ = embedder.model_revision


class FakeRevisionResolutionError(Exception):
    """Stands in for the error of huggingface_hub: no network, and the model is not cached."""


class FakeHub:
    """Stands in for huggingface_hub, which CI does not install: one revision, or an error."""

    def __init__(self, revision: str = "old-revision", error: Exception | None = None) -> None:
        self.revision = revision
        self.error = error
        self.asked_cache_dirs: list[str | None] = []

    def resolve_revision(self, model_name: str, cache_dir: str | None) -> SimpleNamespace:
        self.asked_cache_dirs.append(cache_dir)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(resolved=self.revision)


def install_fake_libraries(monkeypatch: pytest.MonkeyPatch, hub: FakeHub) -> list[str | None]:
    """Replace both optional libraries; return the list of revisions the models are loaded with."""
    loaded_revisions: list[str | None] = []

    def load_model(model_name: str, device: str, revision: str | None) -> FakeTextEncoder:
        loaded_revisions.append(revision)
        # Another program downloads new weights while this one is still loading.
        hub.revision = "new-revision"
        return FakeTextEncoder()

    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    monkeypatch.setitem(
        sys.modules,
        "huggingface_hub.errors",
        SimpleNamespace(RevisionResolutionError=FakeRevisionResolutionError),
    )
    monkeypatch.setitem(
        sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=load_model)
    )
    return loaded_revisions


def test_the_model_is_loaded_with_the_revision_that_is_reported(monkeypatch):
    loaded_revisions = install_fake_libraries(monkeypatch, FakeHub())

    embedder = SentenceTransformersEmbedder(model_name="any/model")
    embedder.embed(["one text"])

    assert embedder.model_revision == "old-revision"
    assert loaded_revisions == ["old-revision"]


def test_the_revision_is_looked_up_in_the_folder_the_model_is_loaded_from(monkeypatch):
    hub = FakeHub()
    install_fake_libraries(monkeypatch, hub)

    monkeypatch.delenv("SENTENCE_TRANSFORMERS_HOME", raising=False)
    load_sentence_transformer("any/model")
    monkeypatch.setenv("SENTENCE_TRANSFORMERS_HOME", "D:/models")
    load_sentence_transformer("any/model")

    assert hub.asked_cache_dirs == [None, "D:/models"]


@pytest.mark.parametrize(
    "error",
    [
        ValueError("not a Hub name"),
        OSError("no such repository"),
        FakeRevisionResolutionError("no network"),
    ],
    ids=["not a Hub name", "no such repository", "no network"],
)
def test_a_model_the_hub_does_not_know_is_loaded_without_a_revision(monkeypatch, error):
    loaded_revisions = install_fake_libraries(monkeypatch, FakeHub(error=error))

    loaded_model = load_sentence_transformer("my-model")

    assert loaded_model.revision is None
    assert loaded_revisions == [None]


def test_a_model_from_a_local_folder_has_no_revision(monkeypatch, tmp_path):
    # The Hub would answer: a model of the same name may exist there.
    loaded_revisions = install_fake_libraries(monkeypatch, FakeHub())

    loaded_model = load_sentence_transformer(str(tmp_path))

    assert loaded_model.revision is None
    assert loaded_revisions == [None]


@pytest.mark.real_model
def test_the_real_default_model_puts_translations_close_together():
    pytest.importorskip("sentence_transformers")
    embedder = SentenceTransformersEmbedder()

    english, hebrew, russian, unrelated = embedder.embed(
        ["The price is capped at 1000", HEBREW_PRICE_CAP, RUSSIAN_PRICE_CAP, "Log in with Google"]
    )

    assert math.isclose(math.hypot(*english), 1.0, rel_tol=1e-4)
    assert cosine_similarity(english, hebrew) > cosine_similarity(english, unrelated)
    assert cosine_similarity(english, russian) > cosine_similarity(english, unrelated)


def test_threads_that_need_the_model_at_once_load_it_once():
    thread_count = 4
    loader = ModelLoaderSpy(FakeTextEncoder())
    all_started = threading.Barrier(thread_count)

    def load_slowly(model_name: str) -> LoadedModel:
        loaded_model = loader(model_name)
        # Long enough for the other threads to ask for the model before this load ends.
        time.sleep(0.05)
        return loaded_model

    embedder = SentenceTransformersEmbedder(model_name="any/model", load_model=load_slowly)

    def embed_one_text(number: int) -> int:
        all_started.wait()
        return len(embedder.embed([f"text {number}"]))

    with ThreadPoolExecutor(thread_count) as executor:
        vector_counts = list(executor.map(embed_one_text, range(thread_count)))

    assert vector_counts == [1] * thread_count
    assert loader.loaded_model_names == ["any/model"]
