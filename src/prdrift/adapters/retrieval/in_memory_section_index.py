"""SectionIndex that keeps the sections in memory: for tests and runs without a database."""

from collections.abc import Sequence

from prdrift.application.embedder import cosine_similarity
from prdrift.application.section_index import (
    DocumentVersion,
    EmbeddedSection,
    EmbeddingModelKey,
    FoundSection,
    SectionIndex,
    check_searchable_vectors,
)

# Vectors are compared only inside one such group.
SectionGroup = tuple[str, DocumentVersion, EmbeddingModelKey]


class InMemorySectionIndex(SectionIndex):
    """Embedded sections of one process; they are gone when it ends."""

    def __init__(self, vector_size: int) -> None:
        self.vector_size = vector_size
        # Inside a group: anchor id → section.
        self.groups: dict[SectionGroup, dict[str, EmbeddedSection]] = {}

    def save_sections(
        self,
        tenant_id: str,
        version: DocumentVersion,
        model: EmbeddingModelKey,
        sections: Sequence[EmbeddedSection],
    ) -> None:
        """Keep the sections; one that is already there stays as it is."""
        check_searchable_vectors([section.vector for section in sections], self.vector_size, model)
        group = self.groups.setdefault((tenant_id, version, model), {})
        for section in sections:
            group.setdefault(section.anchor_id, section)

    def find_nearest(
        self,
        tenant_id: str,
        version: DocumentVersion,
        model: EmbeddingModelKey,
        query_vector: Sequence[float],
        limit: int,
    ) -> list[FoundSection]:
        """Return up to limit sections, the closest first; equal distances go by anchor id."""
        check_searchable_vectors([query_vector], self.vector_size, model)
        found_sections = [
            FoundSection(
                anchor_id=section.anchor_id,
                text=section.text,
                distance=1.0 - cosine_similarity(query_vector, section.vector),
            )
            for section in self.groups.get((tenant_id, version, model), {}).values()
        ]
        found_sections.sort(key=lambda section: (section.distance, section.anchor_id))
        return found_sections[:limit]
