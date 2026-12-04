"""Tests for the in-memory SectionIndex and the checks it shares with the PostgreSQL one."""

import math

import pytest

from prdrift.adapters.retrieval.in_memory_section_index import InMemorySectionIndex
from prdrift.application.accounting import LOCAL_TENANT_ID
from prdrift.application.embedder import BadVectorError, VectorSizeError
from prdrift.application.section_index import (
    DocumentVersion,
    EmbeddedSection,
    EmbeddingModelKey,
)
from prdrift.application.snapshot_store import DocumentKey
from tests.fakes import FakeEmbedder

VERSION = DocumentVersion(document=DocumentKey(name="pricing"), version_number=1)
MODEL = EmbeddingModelKey(name="fake-model", revision="revision-1")


def make_section(anchor_id: str, vector: list[float], text: str = "Some rule.") -> EmbeddedSection:
    return EmbeddedSection(anchor_id=anchor_id, text=text, vector=vector)


def find_anchor_ids(
    index: InMemorySectionIndex,
    version: DocumentVersion = VERSION,
    model: EmbeddingModelKey = MODEL,
) -> list[str]:
    sections = index.find_nearest(LOCAL_TENANT_ID, version, model, [1.0, 0.0], limit=10)
    return [section.anchor_id for section in sections]


def test_the_closest_section_comes_first():
    index = InMemorySectionIndex(vector_size=2)
    sections = [make_section("p-0000", [0.0, 1.0]), make_section("p-0001", [1.0, 0.0])]

    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, sections)

    assert find_anchor_ids(index) == ["p-0001", "p-0000"]


def test_an_empty_list_saves_nothing():
    index = InMemorySectionIndex(vector_size=2)

    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, [])

    assert find_anchor_ids(index) == []


def test_a_section_saved_twice_is_kept_once():
    index = InMemorySectionIndex(vector_size=2)

    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, [make_section("p-0000", [1.0, 0.0])])
    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, [make_section("p-0000", [1.0, 0.0])])

    assert find_anchor_ids(index) == ["p-0000"]


def test_another_revision_or_version_is_not_searched():
    index = InMemorySectionIndex(vector_size=2)
    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, [make_section("p-0000", [1.0, 0.0])])

    new_revision = EmbeddingModelKey(name=MODEL.name, revision="revision-2")
    next_version = DocumentVersion(document=VERSION.document, version_number=2)

    assert find_anchor_ids(index, model=new_revision) == []
    assert find_anchor_ids(index, version=next_version) == []


@pytest.mark.parametrize(
    ("vector", "error_type"),
    [
        ([1.0, 0.0, 0.0], VectorSizeError),
        ([math.nan, 1.0], BadVectorError),
        ([math.inf, 1.0], BadVectorError),
        ([0.0, 0.0], BadVectorError),
    ],
    ids=["wrong size", "NaN", "Inf", "all zeros"],
)
def test_a_bad_vector_is_refused_and_nothing_is_saved(vector, error_type):
    index = InMemorySectionIndex(vector_size=2)
    sections = [make_section("p-0000", [1.0, 0.0]), make_section("p-0001", vector)]

    with pytest.raises(error_type, match="fake-model"):
        index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, sections)

    assert find_anchor_ids(index) == []


def test_the_model_key_comes_from_the_embedder():
    embedder = FakeEmbedder(model_name="some/model", model_revision="abc123")

    assert EmbeddingModelKey.from_embedder(embedder) == EmbeddingModelKey(
        name="some/model", revision="abc123"
    )
