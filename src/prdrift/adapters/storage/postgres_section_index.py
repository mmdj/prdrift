"""SectionIndex in PostgreSQL: the snapshot_sections table with a pgvector column."""

from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, Connection, Engine, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from prdrift.adapters.storage.postgres import (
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


def make_section_conditions(
    tenant_id: str, snapshot_id: int, version: DocumentVersion, model: EmbeddingModelKey
) -> list[ColumnElement[bool]]:
    """Return the WHERE parts that keep the sections of one version, cutter and model."""
    return [
        SnapshotSectionRow.tenant_id == tenant_id,
        SnapshotSectionRow.snapshot_id == snapshot_id,
        SnapshotSectionRow.cutter_version == version.cutter_version,
        SnapshotSectionRow.model_name == model.name,
        SnapshotSectionRow.model_revision == model.revision,
    ]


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
        # The column takes any size (one per model); inside one save all vectors have the same.
        vectors = [section.vector for section in sections]
        check_searchable_vectors(vectors, len(vectors[0]), model)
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
                    "cutter_version": version.cutter_version,
                    "anchor_id": section.anchor_id,
                    "part_number": section.part_number,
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

    def has_sections(
        self, tenant_id: str, version: DocumentVersion, model: EmbeddingModelKey
    ) -> bool:
        """Say whether the version has sections of this model."""
        with open_session(self.bind) as session:
            snapshot_id = find_snapshot_id(session, tenant_id, version)
            if snapshot_id is None:
                return False
            query = (
                select(SnapshotSectionRow.id)
                .where(*make_section_conditions(tenant_id, snapshot_id, version, model))
                .limit(1)
            )
            return session.scalar(query) is not None

    def find_nearest(
        self,
        tenant_id: str,
        version: DocumentVersion,
        model: EmbeddingModelKey,
        query_vector: Sequence[float],
        limit: int,
    ) -> list[FoundSection]:
        """Return up to limit sections, the closest first; equal distances go in document order."""
        check_search_input(query_vector, len(query_vector), model, limit)
        distance = SnapshotSectionRow.embedding.cosine_distance(query_vector)
        with open_session(self.bind) as session:
            snapshot_id = find_snapshot_id(session, tenant_id, version)
            if snapshot_id is None:
                return []
            query = (
                select(SnapshotSectionRow.anchor_id, SnapshotSectionRow.text, distance)
                .where(*make_section_conditions(tenant_id, snapshot_id, version, model))
                .order_by(distance, SnapshotSectionRow.anchor_id, SnapshotSectionRow.part_number)
                .limit(limit)
            )
            return [
                FoundSection(anchor_id=anchor_id, text=text, distance=row_distance)
                for anchor_id, text, row_distance in session.execute(query)
            ]
