"""Embedder that runs a Hugging Face model locally on the CPU through sentence-transformers.

sentence-transformers and PyTorch are the optional "embeddings" dependency group: they are imported
only when the first text is embedded, so importing this module costs nothing without them.
"""

import logging
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal, Protocol, cast, get_args

import numpy as np
from numpy.typing import NDArray

from prdrift import config
from prdrift.application.embedder import Embedder, EmbeddingsNotInstalledError, check_vectors

logger = logging.getLogger(__name__)

# What a text is for the model: the text we search with, or a text that is searched in.
TextRole = Literal["query", "passage"]

# E5-family models were trained with "query: " before the searched-with text and "passage: "
# before the searched-in text, and lose quality without them. The adapter adds the prefix, so the
# rest of the code says only what a text is and never depends on the model in use.
E5_MODEL_NAME_STARTS = ("intfloat/multilingual-e5-", "intfloat/e5-")
E5_PREFIXES: dict[TextRole, str] = {"query": "query: ", "passage": "passage: "}

INSTALL_HINT = "install the optional group: uv sync --extra embeddings"


class TextEncoder(Protocol):
    """The part of a SentenceTransformer model this adapter uses; tests pass a fake."""

    def encode(
        self,
        inputs: Sequence[str],
        *,
        normalize_embeddings: bool,
        convert_to_numpy: bool,
        show_progress_bar: bool,
    ) -> NDArray[np.float32]:
        """Return one row of numbers per input text."""
        ...

    def get_embedding_dimension(self) -> int | None:
        """Return the vector size, or None when the model does not say."""
        ...


def load_sentence_transformer(model_name: str) -> TextEncoder:
    """Load a model from the Hugging Face cache (downloading it on first use) to run on the CPU."""
    try:
        # Imported here, not at the top: the package is optional and takes seconds to import.
        from sentence_transformers import SentenceTransformer
    except ImportError as error:
        raise EmbeddingsNotInstalledError(
            f"sentence-transformers is not installed; {INSTALL_HINT}"
        ) from error
    logger.info("Loading embedding model %s", model_name)
    # trust_remote_code stays False (the default): a model must not run code from its repository.
    model = SentenceTransformer(model_name, device="cpu")
    # The library's encode() accepts and returns more types than TextEncoder names, so mypy cannot
    # match the two by itself.
    return cast(TextEncoder, model)


def find_cached_snapshot_dir(model_name: str) -> Path:
    """Return the folder of the model's current revision in the Hugging Face cache."""
    from huggingface_hub import try_to_load_from_cache

    config_path = try_to_load_from_cache(model_name, "config.json")
    if not isinstance(config_path, str):
        raise FileNotFoundError(f"{model_name} is not in the Hugging Face cache")
    return Path(config_path).parent


def read_cached_revision(model_name: str) -> str | None:
    """Return the commit hash of the cached model, or None for a model without one."""
    try:
        # The cache keeps every revision in snapshots/{commit hash}/.
        return find_cached_snapshot_dir(model_name).name
    except FileNotFoundError, ValueError:
        # A model from a local folder is not in the cache, and huggingface_hub refuses its path
        # with a ValueError. Such a model can embed texts, but its vectors cannot be stored.
        return None


def is_e5_model(model_name: str) -> bool:
    """Return True for an E5-family model, which needs a prefix before every text."""
    return model_name.startswith(E5_MODEL_NAME_STARTS)


class SentenceTransformersEmbedder(Embedder):
    """Turns texts into unit vectors with a local sentence-transformers model.

    The model is loaded once, on the first text to embed, not when the object is created.
    """

    def __init__(
        self,
        model_name: str | None = None,
        text_role: TextRole = "query",
        load_model: Callable[[str], TextEncoder] = load_sentence_transformer,
        read_revision: Callable[[str], str | None] = read_cached_revision,
    ) -> None:
        if text_role not in get_args(TextRole):
            raise ValueError(f"text_role must be 'query' or 'passage', got {text_role!r}")
        if model_name is None:
            self.model_name = config.EMBEDDING_MODEL
        else:
            self.model_name = model_name
        self.text_role = text_role
        self.load_model = load_model
        self.read_revision = read_revision
        self.model: TextEncoder | None = None
        self.revision: str | None = None

    def get_model(self) -> TextEncoder:
        """Return the model, loading it on the first call."""
        if self.model is None:
            self.model = self.load_model(self.model_name)
            # Read now, not when it is asked for: another program may download new weights into
            # the cache later, while this one still works with the old ones.
            self.revision = self.read_revision(self.model_name)
        return self.model

    @property
    def model_revision(self) -> str:
        """Return the commit hash of the loaded weights; loads the model if it is not loaded yet."""
        self.get_model()
        if self.revision is None:
            raise ValueError(
                f"embedding model {self.model_name} has no known revision: "
                "use its full name on the Hugging Face Hub, such as BAAI/bge-m3"
            )
        return self.revision

    @property
    def vector_size(self) -> int:
        """Return the model's vector size; loads the model if it is not loaded yet."""
        size = self.get_model().get_embedding_dimension()
        if size is None:
            raise ValueError(f"embedding model {self.model_name} does not report its vector size")
        return size

    def add_prefix(self, text: str) -> str:
        """Return the text with the prefix the model needs for this role, if any."""
        if is_e5_model(self.model_name):
            return E5_PREFIXES[self.text_role] + text
        return text

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one unit vector per text in input order; a blank text gets a zero vector."""
        if not texts:
            return []
        # dict.fromkeys keeps the first position of every text and drops repeats.
        unique_texts = list(dict.fromkeys(texts))
        texts_with_meaning = [text for text in unique_texts if text.strip()]
        vector_by_text: dict[str, list[float]] = {}
        if texts_with_meaning:
            rows = self.get_model().encode(
                [self.add_prefix(text) for text in texts_with_meaning],
                normalize_embeddings=True,
                convert_to_numpy=True,
                show_progress_bar=False,
            )
            check_vectors(rows, len(texts_with_meaning), self.vector_size, self.model_name)
            # tolist() turns NumPy float32 numbers into plain Python floats.
            vector_by_text = dict(zip(texts_with_meaning, rows.tolist(), strict=True))

        vectors = []
        for text in texts:
            if text in vector_by_text:
                # A copy: a caller that changes one vector must not change its duplicates.
                vectors.append(list(vector_by_text[text]))
            else:
                vectors.append([0.0] * self.vector_size)
        return vectors
