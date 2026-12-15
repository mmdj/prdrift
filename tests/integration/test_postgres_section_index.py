"""PostgresSectionIndex on a real PostgreSQL with pgvector."""

import math

import pytest
from sqlalchemy import Connection, func, select, text

from prdrift.adapters.documents.snapshot_readers import SNAPSHOT_READERS
from prdrift.adapters.storage.postgres import (
    PostgresSnapshotStore,
    SnapshotSectionRow,
)
from prdrift.adapters.storage.postgres_records import PostgresLedger
from prdrift.adapters.storage.postgres_section_index import PostgresSectionIndex
from prdrift.adapters.storage.pull_request_locks import InProcessPullRequestLock
from prdrift.application.accounting import LOCAL_TENANT_ID
from prdrift.application.embed_sections import SectionStorage
from prdrift.application.embedder import BadVectorError, VectorSizeError
from prdrift.application.ingest_document import ingest_document
from prdrift.application.section_index import (
    DocumentVersion,
    EmbeddedSection,
    EmbeddingModelKey,
    search_sections,
)
from prdrift.application.snapshot_store import DocumentKey, ExtractionKey, RequirementSet
from prdrift.domain.models import Snapshot
from prdrift.domain.snapshot import compute_sha256
from tests.fakes import FakeEmbedder, FakeLLMClient

DOCUMENT = DocumentKey(name="pricing")
VERSION = DocumentVersion(document=DOCUMENT, version_number=1)
VECTOR_SIZE = 1024
MODEL = EmbeddingModelKey(name="fake-model", revision="revision-1")


def make_vector(*first_numbers: float) -> list[float]:
    """Return a vector of the model's size: the given numbers, then zeros."""
    return [*first_numbers, *[0.0] * (VECTOR_SIZE - len(first_numbers))]


def make_section(anchor_id: str, vector: list[float]) -> EmbeddedSection:
    return EmbeddedSection(anchor_id=anchor_id, text=f"Text of {anchor_id}.", vector=vector)


def count_rows(connection: Connection) -> int | None:
    return connection.scalar(select(func.count()).select_from(SnapshotSectionRow))


def save_next_version(connection: Connection, markdown: str) -> None:
    """Store this text as the next version of the document."""
    content_hash = compute_sha256(markdown.encode())
    snapshot = Snapshot(
        source_kind="markdown",
        source_name="pricing.md",
        source_hash=content_hash,
        content_hash=content_hash,
        markdown=markdown,
        anchors=(),
        comments=(),
    )
    extraction_key = ExtractionKey(
        content_hash=content_hash, prompt_version="v6", provider="ollama", model="fake-model"
    )
    PostgresSnapshotStore(connection).save_ingest_result(
        LOCAL_TENANT_ID, DOCUMENT, snapshot, RequirementSet(key=extraction_key, requirements=[])
    )


@pytest.fixture
def index(connection: Connection) -> PostgresSectionIndex:
    """Return the index of a database that holds version 1 of the document."""
    save_next_version(connection, "# Pricing\n")
    return PostgresSectionIndex(connection)


def test_saved_sections_come_back_closest_first(index):
    far_section = make_section("p-0000", make_vector(0.0, 1.0))
    close_section = make_section("p-0001", make_vector(1.0, 0.1))
    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, [far_section, close_section])

    found = index.find_nearest(LOCAL_TENANT_ID, VERSION, MODEL, make_vector(1.0), limit=10)

    assert [section.anchor_id for section in found] == ["p-0001", "p-0000"]
    assert found[0].text == "Text of p-0001."
    assert found[1].distance == pytest.approx(1.0)


def test_an_empty_list_saves_nothing(index, connection):
    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, [])

    assert count_rows(connection) == 0


def test_a_section_saved_twice_keeps_one_row(index, connection):
    section = make_section("p-0000", make_vector(1.0))

    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, [section, section])
    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, [section])

    assert count_rows(connection) == 1


def test_sections_of_an_older_model_revision_are_not_returned(index):
    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, [make_section("p-0000", make_vector(1.0))])
    new_revision = EmbeddingModelKey(name=MODEL.name, revision="revision-2")

    def find_with_new_revision() -> list[str]:
        found = index.find_nearest(
            LOCAL_TENANT_ID, VERSION, new_revision, make_vector(1.0), limit=10
        )
        return [section.anchor_id for section in found]

    assert find_with_new_revision() == []

    # Embedded again, the same section is found next to its old row.
    index.save_sections(
        LOCAL_TENANT_ID, VERSION, new_revision, [make_section("p-0000", make_vector(1.0))]
    )
    assert find_with_new_revision() == ["p-0000"]


def test_sections_of_another_model_are_not_returned(index):
    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, [make_section("p-0000", make_vector(1.0))])
    other_model = EmbeddingModelKey(name="other-model", revision=MODEL.revision)

    found = index.find_nearest(LOCAL_TENANT_ID, VERSION, other_model, make_vector(1.0), limit=10)

    assert found == []


@pytest.mark.parametrize(
    ("bad_vector", "error_type"),
    [
        ([1.0] * 384, VectorSizeError),
        (make_vector(math.nan), BadVectorError),
        (make_vector(math.inf), BadVectorError),
        (make_vector(0.0), BadVectorError),
        # Not zero in Python, but zero in pgvector, which keeps shorter numbers.
        (make_vector(1e-60), BadVectorError),
    ],
    ids=["wrong size", "NaN", "Inf", "all zeros", "almost zero"],
)
def test_a_bad_vector_is_refused_and_no_row_is_saved(index, connection, bad_vector, error_type):
    sections = [make_section("p-0000", make_vector(1.0)), make_section("p-0001", bad_vector)]

    with pytest.raises(error_type, match="fake-model"):
        index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, sections)

    assert count_rows(connection) == 0


def test_sections_of_an_unknown_version_are_refused(index):
    unknown_version = DocumentVersion(document=DOCUMENT, version_number=9)

    with pytest.raises(ValueError, match="pricing has no stored version 9"):
        index.save_sections(
            LOCAL_TENANT_ID, unknown_version, MODEL, [make_section("p-0000", make_vector(1.0))]
        )


def test_another_tenant_finds_and_saves_nothing_under_this_document(index):
    section = make_section("p-0000", make_vector(1.0))
    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, [section])

    assert index.find_nearest("other", VERSION, MODEL, make_vector(1.0), limit=10) == []
    with pytest.raises(ValueError, match="no stored version"):
        index.save_sections("other", VERSION, MODEL, [section])


@pytest.mark.parametrize(
    ("limit", "expected_anchor_ids"),
    [(0, []), (1, ["p-0001"]), (2, ["p-0001", "p-0002"]), (99, ["p-0001", "p-0002", "p-0003"])],
)
def test_the_limit_cuts_the_list_and_equal_sections_go_by_anchor_id(
    index, connection, limit, expected_anchor_ids
):
    # An index scan returns the rows by anchor id already, so it would hide a missing ORDER BY.
    connection.execute(text("SET LOCAL enable_indexscan = off"))
    connection.execute(text("SET LOCAL enable_bitmapscan = off"))
    # Equally close, saved in another order.
    sections = [
        make_section(anchor_id, make_vector(1.0)) for anchor_id in ("p-0003", "p-0001", "p-0002")
    ]
    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, sections)

    found = index.find_nearest(LOCAL_TENANT_ID, VERSION, MODEL, make_vector(1.0), limit=limit)

    assert [section.anchor_id for section in found] == expected_anchor_ids


def test_a_version_without_sections_gives_an_empty_list(index):
    assert index.find_nearest(LOCAL_TENANT_ID, VERSION, MODEL, make_vector(1.0), limit=10) == []


def test_a_search_stays_inside_one_version(index, connection):
    save_next_version(connection, "# Pricing, second version\n")
    second_version = DocumentVersion(document=DOCUMENT, version_number=2)
    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, [make_section("p-0001", make_vector(1.0))])
    index.save_sections(
        LOCAL_TENANT_ID, second_version, MODEL, [make_section("p-0002", make_vector(1.0))]
    )

    found = index.find_nearest(LOCAL_TENANT_ID, second_version, MODEL, make_vector(1.0), limit=10)

    assert [section.anchor_id for section in found] == ["p-0002"]


def test_a_zero_query_vector_and_a_negative_limit_are_refused(index):
    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, [make_section("p-0000", make_vector(1.0))])

    with pytest.raises(BadVectorError, match="length 1"):
        index.find_nearest(LOCAL_TENANT_ID, VERSION, MODEL, make_vector(0.0), limit=10)
    with pytest.raises(ValueError, match="limit must not be negative"):
        index.find_nearest(LOCAL_TENANT_ID, VERSION, MODEL, make_vector(1.0), limit=-1)


def test_has_sections_is_true_only_for_the_stored_version_model_and_cutter(index):
    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, [make_section("p-0000", make_vector(1.0))])

    assert index.has_sections(LOCAL_TENANT_ID, VERSION, MODEL)
    assert not index.has_sections("other", VERSION, MODEL)
    for changed_version in ({"version_number": 2}, {"cutter_version": 99}):
        other_version = VERSION.model_copy(update=changed_version)
        assert not index.has_sections(LOCAL_TENANT_ID, other_version, MODEL)
    other_revision = EmbeddingModelKey(name=MODEL.name, revision="revision-2")
    assert not index.has_sections(LOCAL_TENANT_ID, VERSION, other_revision)


def test_sections_of_an_older_cutter_are_not_mixed_with_the_new_ones(index, connection):
    new_cutter = VERSION.model_copy(update={"cutter_version": 99})
    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, [make_section("p-0000", make_vector(1.0))])
    index.save_sections(
        LOCAL_TENANT_ID, new_cutter, MODEL, [make_section("p-0000", make_vector(1.0))]
    )

    found = index.find_nearest(LOCAL_TENANT_ID, new_cutter, MODEL, make_vector(1.0), limit=10)

    assert len(found) == 1
    assert count_rows(connection) == 2


def test_the_pieces_of_one_long_line_are_all_stored_in_order(index):
    pieces = [
        EmbeddedSection(
            anchor_id="p-0000", part_number=number, text=f"Piece {number}.", vector=make_vector(1.0)
        )
        for number in (2, 1)
    ]
    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, pieces)

    found = index.find_nearest(LOCAL_TENANT_ID, VERSION, MODEL, make_vector(1.0), limit=10)

    assert [section.text for section in found] == ["Piece 1.", "Piece 2."]


def test_vectors_of_the_smaller_fallback_model_are_stored_next_to_the_others(index):
    fallback_model = EmbeddingModelKey(name="fallback-model", revision="revision-1")
    small_vector = [1.0] + [0.0] * 383
    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, [make_section("p-0000", make_vector(1.0))])
    index.save_sections(
        LOCAL_TENANT_ID, VERSION, fallback_model, [make_section("p-0001", small_vector)]
    )

    found = index.find_nearest(LOCAL_TENANT_ID, VERSION, fallback_model, small_vector, limit=10)

    assert [section.anchor_id for section in found] == ["p-0001"]


def test_an_ingest_embeds_each_version_once(connection, tmp_path):
    path = tmp_path / "pricing.md"
    embedder = FakeEmbedder(vector_size=VECTOR_SIZE)
    section_storage = SectionStorage(
        section_index=PostgresSectionIndex(connection), embedder=embedder
    )
    ledger = PostgresLedger(connection)

    def ingest(markdown: str) -> None:
        path.write_text(markdown, encoding="utf-8")
        ingest_document(
            path,
            FakeLLMClient('{"requirements": []}', provider="ollama", model="fake-model"),
            ledger=ledger,
            document=DOCUMENT,
            snapshot_store=PostgresSnapshotStore(connection),
            snapshot_readers=SNAPSHOT_READERS,
            tenant_id=LOCAL_TENANT_ID,
            run_entries=[],
            ingest_lock=InProcessPullRequestLock(),
            section_storage=section_storage,
        )

    first_text = "# Pricing\n\nAt most 50%.\n"
    ingest(first_text)
    ingest(first_text)
    assert embedder.calls == [["Pricing\n\nAt most 50%."]]

    ingest("# Pricing\n\nAt most 60%.\n")
    assert embedder.calls[1:] == [["Pricing\n\nAt most 60%."]]
    question = "Pricing\n\nAt most 50%."
    for version_number, text_of_version in ((1, "At most 50%."), (2, "At most 60%.")):
        version = DocumentVersion(document=DOCUMENT, version_number=version_number)
        [found] = search_sections(
            section_storage.section_index, embedder, LOCAL_TENANT_ID, version, question, limit=10
        )
        assert found.text.endswith(text_of_version)

    # The first text again is version 3 (a reverted PRD), so it is embedded for that version.
    ingest(first_text)
    third_version = DocumentVersion(document=DOCUMENT, version_number=3)
    model = EmbeddingModelKey.from_embedder(embedder)
    assert section_storage.section_index.has_sections(LOCAL_TENANT_ID, third_version, model)
