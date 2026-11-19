"""The snapshot reader for each supported file suffix; the entry points pass this map to ingest."""

from prdrift.adapters.documents.docx_reader import read_docx_snapshot
from prdrift.adapters.documents.markdown_reader import read_markdown_snapshot
from prdrift.application.ingest_document import SnapshotReader

# Other formats are out of scope for v0 (PRD NG-4).
SNAPSHOT_READERS: dict[str, SnapshotReader] = {
    ".docx": read_docx_snapshot,
    ".md": read_markdown_snapshot,
}
