"""Where the application keeps embedded PRD sections and searches them: the SectionIndex port.

A search by meaning (PRD F-10) turns the question into a vector and returns the sections whose
vectors are closest to it. Code is not here: its text and vectors live in memory for one run only
(PRD OQ-11), where rank_by_similarity() in embedder.py is enough.
"""

import logging
import math
from abc import abstractmethod
from collections.abc import Sequence
from typing import Protocol

from pydantic import BaseModel

from prdrift.application.embedder import BadVectorError, Embedder, check_vectors
from prdrift.application.snapshot_store import DocumentKey
from prdrift.domain.models import SnapshotSection
from prdrift.domain.snapshot import SECTION_CUTTER_VERSION

logger = logging.getLogger(__name__)

# Rounding inside a model moves the length of its vectors a little away from 1.
VECTOR_LENGTH_TOLERANCE = 0.01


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
    # Sections of the same text cut in two ways are never mixed either: after a change of the
    # cutter the old sections are no longer found, and the version is embedded again.
    cutter_version: int = SECTION_CUTTER_VERSION


class EmbeddedSection(SnapshotSection):
    """One PRD section with its vector, ready to store."""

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
    def has_sections(
        self, tenant_id: str, version: DocumentVersion, model: EmbeddingModelKey
    ) -> bool:
        """Say whether this version is already embedded with this model and revision.

        save_sections() stores all or none, so one stored section means the whole version is there.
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
        version was never embedded with this revision. A zero query vector (a blank question) and
        a negative limit are refused.
        """
        ...


def check_searchable_vectors(
    vectors: Sequence[Sequence[float]], expected_size: int, model: EmbeddingModelKey
) -> None:
    """Raise an error unless every vector can be stored and searched with cosine distance."""
    check_vectors(vectors, len(vectors), expected_size, model.name)
    for vector in vectors:
        # embed() promises length 1, or all zeros for a blank text. A zero vector has no direction,
        # and pgvector counts with short numbers: very small or large ones give NaN distances.
        length = math.hypot(*vector)
        if not math.isclose(length, 1.0, abs_tol=VECTOR_LENGTH_TOLERANCE):
            raise BadVectorError(
                f"embedding model {model.name}: expected a vector of length 1, got {length:.3g} "
                "(0 means a blank text)"
            )


def check_search_input(
    query_vector: Sequence[float], expected_size: int, model: EmbeddingModelKey, limit: int
) -> None:
    """Raise an error unless a search with this vector and limit has a meaningful answer."""
    if limit < 0:
        raise ValueError(f"limit must not be negative, got {limit}")
    check_searchable_vectors([query_vector], expected_size, model)


def search_sections(
    section_index: SectionIndex,
    embedder: Embedder,
    tenant_id: str,
    version: DocumentVersion,
    question: str,
    limit: int,
) -> list[FoundSection]:
    """Embed the question and return up to limit sections of the version, the closest first.

    Only sections embedded by this embedder's model and revision are searched (ADR-0022,
    ADR-0023 point 3). After a switch of PRDRIFT_EMBEDDER the stored vectors belong to the other
    model: they are never used, the answer is empty, and a WARNING says the sections need to be
    embedded again with this model.
    """
    model = EmbeddingModelKey.from_embedder(embedder)
    query_vector = embedder.embed([question])[0]
    found_sections = section_index.find_nearest(tenant_id, version, model, query_vector, limit)
    if not found_sections and limit > 0:
        logger.warning(
            "document %s v%d has no sections embedded with %s (revision %s); vectors of another "
            "embedder are never used: embed the sections again with this one",
            version.document.name,
            version.version_number,
            model.name,
            model.revision,
        )
    return found_sections
