"""Where the application keeps embedded PRD sections and searches them: the SectionIndex port.

A search by meaning (PRD F-10) turns the question into a vector and returns the sections whose
vectors are closest to it. Code is not here: its text and vectors live in memory for one run only
(PRD OQ-11), where rank_by_similarity() in embedder.py is enough.
"""

from abc import abstractmethod
from collections.abc import Sequence
from typing import Protocol

from pydantic import BaseModel

from prdrift.application.embedder import BadVectorError, Embedder, check_vectors
from prdrift.application.snapshot_store import DocumentKey


class EmbeddingModelKey(BaseModel, frozen=True):
    """Which model, and which exact weights of it, made a vector (ADR-0022)."""

    name: str
    revision: str

    @classmethod
    def from_embedder(cls, embedder: Embedder) -> EmbeddingModelKey:
        """Return the key of the model behind this embedder."""
        return cls(name=embedder.model_name, revision=embedder.model_revision)


class DocumentVersion(BaseModel, frozen=True):
    """One stored version of a document: a search never mixes the texts of two versions."""

    document: DocumentKey
    version_number: int


class EmbeddedSection(BaseModel, frozen=True):
    """One PRD section with its vector, ready to store."""

    # The anchor of the section's first line in the snapshot.
    anchor_id: str
    text: str
    vector: list[float]


class FoundSection(BaseModel, frozen=True):
    """One section a search returned."""

    anchor_id: str
    text: str
    # Cosine distance from the question: 0 is the same direction, 2 is the opposite one.
    distance: float


class SectionIndex(Protocol):
    """Anything that can store embedded sections and find the ones closest to a vector."""

    @abstractmethod
    def save_sections(
        self,
        tenant_id: str,
        version: DocumentVersion,
        model: EmbeddingModelKey,
        sections: Sequence[EmbeddedSection],
    ) -> None:
        """Store the sections, all or none; a section already stored for this model stays as it is.

        A blank section has a zero vector and is refused: leave it out.
        """
        ...

    @abstractmethod
    def find_nearest(
        self,
        tenant_id: str,
        version: DocumentVersion,
        model: EmbeddingModelKey,
        query_vector: Sequence[float],
        limit: int,
    ) -> list[FoundSection]:
        """Return up to limit sections of the version, the closest first.

        Only vectors of the same model and revision are compared. An empty list can mean that the
        version was never embedded with this revision.
        """
        ...


def check_searchable_vectors(
    vectors: Sequence[Sequence[float]], expected_size: int, model: EmbeddingModelKey
) -> None:
    """Raise an error unless every vector can be stored and searched with cosine distance."""
    check_vectors(vectors, len(vectors), expected_size, model.name)
    if any(not any(vector) for vector in vectors):
        # A zero vector has no direction, so its cosine distance to anything is undefined.
        raise BadVectorError(f"embedding model {model.name}: a vector is all zeros (a blank text?)")
