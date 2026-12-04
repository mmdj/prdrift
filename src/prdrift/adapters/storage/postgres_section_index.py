"""SectionIndex in PostgreSQL: the snapshot_sections table with a pgvector column."""

from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import Connection, Engine, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from prdrift.adapters.storage.postgres import (
    SECTION_VECTOR_SIZE,
    SnapshotRow,
    SnapshotSectionRow,
    make_document_id_query,
)
from prdrift.adapters.storage.postgres_records import open_session
from prdrift.application.section_index import (
    DocumentVersion,
    EmbeddedSection,
    EmbeddingModelKey,
    FoundSection,
    SectionIndex,
    check_search_input,
    check_searchable_vectors,
)


def find_snapshot_id(session: Session, tenant_id: str, version: DocumentVersion) -> int | None:
    """Return the id of the snapshot that is this version of the document, or None."""
    document_id = make_document_id_query(tenant_id, version.document).scalar_subquery()
    return session.scalar(
        select(SnapshotRow.id).where(
            SnapshotRow.tenant_id == tenant_id,
            SnapshotRow.source_document_id == document_id,
            SnapshotRow.version_number == version.version_number,
        )
    )


class PostgresSectionIndex(SectionIndex):
    """Embedded PRD sections in PostgreSQL; every query filters by tenant_id (AP-6)."""

    def __init__(self, bind: Engine | Connection) -> None:
        # An Engine in the program, a Connection that is rolled back in the tests.
        self.bind = bind

    def save_sections(
        self,
        tenant_id: str,
        version: DocumentVersion,
        model: EmbeddingModelKey,
        sections: Sequence[EmbeddedSection],
    ) -> None:
        """Store the sections in one transaction; ValueError when the version is not stored."""
        if not sections:
            return
        check_searchable_vectors(
            [section.vector for section in sections], SECTION_VECTOR_SIZE, model
        )
        created_at = datetime.now(UTC)
        with open_session(self.bind) as session, session.begin():
            snapshot_id = find_snapshot_id(session, tenant_id, version)
            if snapshot_id is None:
                raise ValueError(
                    f"{version.document.name} has no stored version {version.version_number}"
                )
            rows = [
                {
                    "tenant_id": tenant_id,
                    "snapshot_id": snapshot_id,
                    "anchor_id": section.anchor_id,
                    "text": section.text,
                    "model_name": model.name,
                    "model_revision": model.revision,
                    "embedding": section.vector,
                    "created_at": created_at,
                }
                for section in sections
            ]
            # A snapshot never changes, so a section stored before is the same section.
            session.execute(
                insert(SnapshotSectionRow).on_conflict_do_nothing(
                    constraint="uq_snapshot_sections_embedded_section"
                ),
                rows,
            )

    def find_nearest(
        self,
        tenant_id: str,
        version: DocumentVersion,
        model: EmbeddingModelKey,
        query_vector: Sequence[float],
        limit: int,
    ) -> list[FoundSection]:
        """Return up to limit sections, the closest first; equal distances go by anchor id."""
        check_search_input(query_vector, SECTION_VECTOR_SIZE, model, limit)
        distance = SnapshotSectionRow.embedding.cosine_distance(query_vector)
        with open_session(self.bind) as session:
            snapshot_id = find_snapshot_id(session, tenant_id, version)
            if snapshot_id is None:
                return []
            query = (
                select(SnapshotSectionRow.anchor_id, SnapshotSectionRow.text, distance)
                .where(
                    SnapshotSectionRow.tenant_id == tenant_id,
                    SnapshotSectionRow.snapshot_id == snapshot_id,
                    SnapshotSectionRow.model_name == model.name,
                    SnapshotSectionRow.model_revision == model.revision,
                )
                .order_by(distance, SnapshotSectionRow.anchor_id)
                .limit(limit)
            )
            return [
                FoundSection(anchor_id=anchor_id, text=text, distance=row_distance)
                for anchor_id, text, row_distance in session.execute(query)
            ]
