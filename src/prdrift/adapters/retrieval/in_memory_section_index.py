"""SectionIndex that keeps the sections in memory: for tests and runs without a database.

It has no list of stored documents, so it accepts sections of any version; PostgresSectionIndex
refuses a version that is not in the database.
"""

from collections.abc import Sequence

from prdrift.application.embedder import cosine_similarity
from prdrift.application.section_index import (
    DocumentVersion,
    EmbeddedSection,
    EmbeddingModelKey,
    FoundSection,
    SectionIndex,
    check_search_input,
    check_searchable_vectors,
)

# Vectors are compared only inside one such group: the tenant, the host and id of the repository
# (None for a document registered by name), the document name, its version, the version of the
# section cutter and the model.
SectionGroup = tuple[str, tuple[str, int] | None, str, int, int, EmbeddingModelKey]


def make_section_group(
    tenant_id: str, version: DocumentVersion, model: EmbeddingModelKey
) -> SectionGroup:
    """Return the group of these sections; it stays the same when the repository is renamed."""
    repository = version.document.repository
    if repository is None:
        repository_id = None
    else:
        repository_id = (repository.host, repository.external_id)
    return (
        tenant_id,
        repository_id,
        version.document.name,
        version.version_number,
        version.cutter_version,
        model,
    )


class InMemorySectionIndex(SectionIndex):
    """Embedded sections of one process; they are gone when it ends."""

    def __init__(self, vector_size: int) -> None:
        self.vector_size = vector_size
        # Inside a group: anchor id and part number → section.
        self.groups: dict[SectionGroup, dict[tuple[str, int], EmbeddedSection]] = {}

    def save_sections(
        self,
        tenant_id: str,
        version: DocumentVersion,
        model: EmbeddingModelKey,
        sections: Sequence[EmbeddedSection],
    ) -> None:
        """Keep the sections; one that is already there stays as it is."""
        check_searchable_vectors([section.vector for section in sections], self.vector_size, model)
        group = self.groups.setdefault(make_section_group(tenant_id, version, model), {})
        for section in sections:
            group.setdefault((section.anchor_id, section.part_number), section)

    def has_sections(
        self, tenant_id: str, version: DocumentVersion, model: EmbeddingModelKey
    ) -> bool:
        """Say whether the version has sections of this model."""
        return bool(self.groups.get(make_section_group(tenant_id, version, model)))

    def find_nearest(
        self,
        tenant_id: str,
        version: DocumentVersion,
        model: EmbeddingModelKey,
        query_vector: Sequence[float],
        limit: int,
    ) -> list[FoundSection]:
        """Return up to limit sections, the closest first; equal distances go in document order."""
        check_search_input(query_vector, self.vector_size, model, limit)
        group = self.groups.get(make_section_group(tenant_id, version, model), {})
        # Sorted before the search: the stable sort below keeps this order for equal distances.
        sections = [section for _, section in sorted(group.items(), key=lambda item: item[0])]
        found_sections = [
            FoundSection(
                anchor_id=section.anchor_id,
                text=section.text,
                distance=1.0 - cosine_similarity(query_vector, section.vector),
            )
            for section in sections
        ]
        found_sections.sort(key=lambda section: section.distance)
        return found_sections[:limit]
