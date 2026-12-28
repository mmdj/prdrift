"""The embedder port: turns texts into vectors, and the pure functions that compare those vectors.

An embedding is a list of numbers that stands for the meaning of a text: texts with a similar
meaning get vectors that point in a similar direction, in any of the languages the model knows.
The code search for a large PR (PRD F-10) is built on this. Adapters in
prdrift.adapters.retrieval implement Embedder; NumPy stays out of domain/, which keeps only rules.
"""

from abc import abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

import numpy as np
from numpy.typing import ArrayLike, NDArray

# What a text is for the model: the text we search with, or a text that is searched in.
TextRole = Literal["query", "passage"]


class EmbeddingsNotInstalledError(Exception):
    """The optional "embeddings" dependency group (sentence-transformers, PyTorch) is not installed.

    It is optional because it adds about 0.7 GB; the base install and CI do without it.
    """


# A remote service's own error text is shown up to this length in an EmbeddingServiceError.
MAX_ERROR_TEXT_CHARACTERS = 200


def make_one_line(text: str) -> str:
    """Return a service's error text on one line, cut to MAX_ERROR_TEXT_CHARACTERS."""
    one_line = " ".join(text.split())
    if len(one_line) > MAX_ERROR_TEXT_CHARACTERS:
        return one_line[:MAX_ERROR_TEXT_CHARACTERS] + "..."
    return one_line


class EmbeddingServiceError(Exception):
    """A remote embedding service gave no vectors: a bad token, a limit, an outage or a bad answer.

    The message is one line for a log or a CLI user and never holds the token. A run that gets it
    fails and can be sent again; it never switches to another model halfway (ADR-0023).
    """

    def __init__(
        self, message: str, public_reason: str = "the embedding service gave no usable answer"
    ) -> None:
        super().__init__(message)
        # The reason in our own words, for a public PR comment: the message may hold the
        # service's own text, which can name the account. General unless the adapter says more.
        self.public_reason = public_reason


class VectorSizeError(ValueError):
    """Two vectors that should be compared have different sizes.

    It happens when vectors from two different models are mixed: their sizes differ, and even when
    they match, the numbers of two models mean different things and cannot be compared.
    """


class BadVectorError(ValueError):
    """Vectors that cannot be compared or stored: too many or too few, NaN, Inf or a wrong length."""


@dataclass(frozen=True)
class EmbeddingUsage:
    """What one embed() call sent to the model, for the ledger (ADR-0023 point 8)."""

    # Distinct texts with meaning that the model embedded; repeats and blank texts are not sent.
    text_count: int
    # Input tokens as the provider counted them; None when nobody counted them.
    input_tokens: int | None
    # Set when input_tokens is an estimate, and says how it was made.
    token_count_note: str | None = None


@dataclass(frozen=True)
class EmbeddedTexts:
    """The vectors of one embed() call and what producing them took."""

    vectors: list[list[float]]
    usage: EmbeddingUsage


def count_texts_to_embed(texts: Sequence[str]) -> int:
    """Return how many distinct texts with meaning are in the list: what an embedder embeds."""
    return len({text for text in texts if text.strip()})


class Embedder(Protocol):
    """Any model that turns texts into vectors of one fixed size.

    Adapters name this interface as their base class (class SentenceTransformersEmbedder(Embedder)),
    as with LLMClient, so a type checker verifies the contract at the class.
    """

    # Who runs the model, for the ledger: "local" for this machine, "cloudflare" for Workers AI.
    provider: str
    # The model the vectors come from. Vectors of different models can never be compared, so it is
    # stored next to every vector.
    model_name: str
    # The longest text in UTF-8 bytes the model reads without cutting it, when that limit is
    # enforced before sending; None when there is none or the provider refuses a long text itself.
    # The code chunker cuts chunks to it (split_long_chunks), so no chunk is refused or cut.
    max_text_bytes: int | None = None

    @property
    @abstractmethod
    def model_revision(self) -> str:
        """Return the exact version of the model's weights, for example a commit hash.

        The same model name can get new weights, and their vectors cannot be compared with the
        old ones, so the revision is stored next to every vector too (ADR-0022).
        """
        ...

    @property
    @abstractmethod
    def vector_size(self) -> int:
        """Return how many numbers every vector of this model has."""
        ...

    @abstractmethod
    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one vector per text, in input order; each has length 1, or is all zeros.

        A blank text gets a zero vector: it has no meaning, so it is similar to nothing.
        """
        ...

    def close(self) -> None:
        """Free what the embedder holds open, such as network connections; nothing by default.

        The local model keeps no connection; the Cloudflare embedder closes its HTTP client.
        """
        # An explicit return: an empty body would make the method abstract for mypy.
        return

    def embed_and_count(self, texts: Sequence[str]) -> EmbeddedTexts:
        """Return the vectors of embed() and what was sent; the token count is unknown here.

        An adapter whose provider reports token counts (Cloudflare) overrides this method; the
        local model costs nothing per token, so its count stays None.
        """
        vectors = self.embed(texts)
        return EmbeddedTexts(
            vectors=vectors,
            usage=EmbeddingUsage(text_count=count_texts_to_embed(texts), input_tokens=None),
        )


@dataclass(frozen=True)
class SearchEmbedders:
    """The two embedders of one search: one for the questions, one for the texts searched in.

    A model such as Qwen3 or voyage-4 embeds a question differently from a text, so a search needs
    one embedder per role, and both must be the same model: vectors of two models never compare.
    """

    query_embedder: Embedder
    passage_embedder: Embedder

    def __post_init__(self) -> None:
        """Refuse two embedders of different models or revisions."""
        query_model = (self.query_embedder.model_name, self.query_embedder.model_revision)
        passage_model = (self.passage_embedder.model_name, self.passage_embedder.model_revision)
        if query_model != passage_model:
            raise ValueError(
                f"the query and passage embedders of one search must be one model, got "
                f"{query_model[0]} ({query_model[1]}) and {passage_model[0]} ({passage_model[1]})"
            )

    def close(self) -> None:
        """Close both embedders, the second one also when closing the first one fails."""
        try:
            self.query_embedder.close()
        finally:
            self.passage_embedder.close()


def check_vectors(
    vectors: Sequence[Sequence[float]] | NDArray[np.floating],
    expected_count: int,
    expected_size: int,
    model_name: str,
) -> None:
    """Raise an error that names the model unless the vectors have this count and size, no NaN/Inf.

    One NaN in a stored vector makes every comparison with it NaN, and the search then returns a
    wrong order without any error. So vectors are checked before anything uses them.
    """
    if len(vectors) != expected_count:
        raise BadVectorError(
            f"embedding model {model_name}: expected {expected_count} vectors, got {len(vectors)}"
        )
    for vector in vectors:
        vector_size = np.size(vector)
        if vector_size != expected_size:
            raise VectorSizeError(
                f"embedding model {model_name}: expected vectors of {expected_size} numbers, "
                f"got {vector_size}"
            )
        if not np.all(np.isfinite(vector)):
            raise BadVectorError(f"embedding model {model_name}: a vector contains NaN or Inf")


def check_same_size(first_size: int, second_size: int) -> None:
    """Raise VectorSizeError when two vector sizes differ."""
    if first_size != second_size:
        raise VectorSizeError(
            f"cannot compare vectors of different sizes: {first_size} and {second_size}; "
            "were they made by different embedding models?"
        )


def to_float_array(vectors: ArrayLike) -> NDArray[np.float64]:
    """Return the input as a NumPy float array; rows of different sizes raise VectorSizeError.

    Without the check NumPy fails on such rows with an unclear "inhomogeneous shape" error.
    """
    if isinstance(vectors, Sequence):
        row_sizes = sorted({len(row) for row in vectors if isinstance(row, Sequence | np.ndarray)})
        if len(row_sizes) > 1:
            check_same_size(row_sizes[0], row_sizes[-1])
    return np.asarray(vectors, dtype=np.float64)


def scale_rows_to_unit_length(rows: NDArray[np.float64]) -> NDArray[np.float64]:
    """Return the rows of a 2-D array scaled to length 1; zero rows stay zero."""
    lengths = np.linalg.norm(rows, axis=1, keepdims=True)
    # A zero vector has length 0, and 0 / 0 is NaN. Dividing by 1 leaves it zero instead, so its
    # similarity to anything is 0.0.
    lengths[lengths == 0] = 1.0
    return rows / lengths


def to_unit_vector(vector: ArrayLike) -> NDArray[np.float64]:
    """Return one vector scaled to length 1; anything but a flat list of numbers is an error.

    A list of vectors passed by mistake (all of embed()'s result instead of one item) must fail
    loudly: silently taking its first row would give a plausible but wrong answer.
    """
    array = to_float_array(vector)
    if array.ndim != 1:
        raise ValueError(
            f"expected one vector (a flat list of numbers), got an array of shape {array.shape}"
        )
    # Scaled as a table of one row, then flattened back into one vector.
    return scale_rows_to_unit_length(array.reshape(1, -1)).reshape(-1)


def to_unit_rows(vectors: ArrayLike) -> NDArray[np.float64]:
    """Return a list of vectors as the rows of a 2-D array, each scaled to length 1.

    After this step the cosine of two rows is their dot product, so it is computed once per
    vector, not once per pair. An empty list gives an array with no rows.
    """
    array = to_float_array(vectors)
    if array.size == 0:
        return np.empty((0, 0), dtype=np.float64)
    if array.ndim != 2:
        raise ValueError(f"expected a list of vectors, got an array of shape {array.shape}")
    return scale_rows_to_unit_length(array)


def cosine_similarity(first: ArrayLike, second: ArrayLike) -> float:
    """Return how close two vectors point, from -1.0 to 1.0; 0.0 when either is all zeros."""
    first_vector = to_unit_vector(first)
    second_vector = to_unit_vector(second)
    check_same_size(first_vector.size, second_vector.size)
    return float(first_vector @ second_vector)


def rank_by_similarity(query: ArrayLike, candidates: ArrayLike) -> list[int]:
    """Return the indexes of the candidates, the most similar to the query first.

    One matrix product compares the query with every candidate. Candidates with equal similarity
    keep their input order (a stable sort), so the same input always gives the same ranking.
    """
    query_vector = to_unit_vector(query)
    candidate_rows = to_unit_rows(candidates)
    if candidate_rows.size == 0:
        return []
    check_same_size(query_vector.size, candidate_rows.shape[1])
    similarities = candidate_rows @ query_vector
    # argsort sorts from low to high, so sort the negative similarities to get high to low.
    order = np.argsort(-similarities, kind="stable")
    return [int(index) for index in order]
