"""Tests for the in-memory SectionIndex and the checks it shares with the PostgreSQL one."""

import logging
import math

import pytest

from prdrift.adapters.retrieval.in_memory_section_index import InMemorySectionIndex
from prdrift.application.accounting import LOCAL_TENANT_ID
from prdrift.application.embedder import BadVectorError, VectorSizeError
from prdrift.application.section_index import (
    DocumentVersion,
    EmbeddedSection,
    EmbeddingModelKey,
    search_sections,
)
from prdrift.application.snapshot_store import DocumentKey, RepositoryKey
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
        ([1e-60, 0.0], BadVectorError),
        ([3.0, 4.0], BadVectorError),
    ],
    ids=["wrong size", "NaN", "Inf", "all zeros", "almost zero", "too long"],
)
def test_a_bad_vector_is_refused_and_nothing_is_saved(vector, error_type):
    index = InMemorySectionIndex(vector_size=2)
    sections = [make_section("p-0000", [1.0, 0.0]), make_section("p-0001", vector)]

    with pytest.raises(error_type, match="fake-model"):
        index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, sections)

    assert find_anchor_ids(index) == []


@pytest.mark.parametrize(
    ("limit", "expected_anchor_ids"),
    [(0, []), (1, ["p-0001"]), (2, ["p-0001", "p-0002"]), (99, ["p-0001", "p-0002", "p-0003"])],
)
def test_the_limit_cuts_the_list_and_equal_sections_go_by_anchor_id(limit, expected_anchor_ids):
    index = InMemorySectionIndex(vector_size=2)
    # Equally close, saved in another order.
    sections = [make_section(anchor_id, [1.0, 0.0]) for anchor_id in ("p-0003", "p-0001", "p-0002")]
    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, sections)

    found = index.find_nearest(LOCAL_TENANT_ID, VERSION, MODEL, [1.0, 0.0], limit=limit)

    assert [section.anchor_id for section in found] == expected_anchor_ids


def test_a_zero_query_vector_and_a_negative_limit_are_refused():
    index = InMemorySectionIndex(vector_size=2)
    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, [make_section("p-0000", [1.0, 0.0])])

    with pytest.raises(BadVectorError, match="length 1"):
        index.find_nearest(LOCAL_TENANT_ID, VERSION, MODEL, [0.0, 0.0], limit=10)
    with pytest.raises(ValueError, match="limit must not be negative"):
        index.find_nearest(LOCAL_TENANT_ID, VERSION, MODEL, [1.0, 0.0], limit=-1)


def test_each_tenant_finds_only_its_own_sections():
    index = InMemorySectionIndex(vector_size=2)
    for tenant_id in (LOCAL_TENANT_ID, "other"):
        section = make_section("p-0000", [1.0, 0.0], text=f"Rule of {tenant_id}.")
        index.save_sections(tenant_id, VERSION, MODEL, [section])

    found = index.find_nearest(LOCAL_TENANT_ID, VERSION, MODEL, [1.0, 0.0], limit=10)

    assert [section.text for section in found] == ["Rule of local."]


def test_sections_of_a_renamed_repository_are_still_found():
    index = InMemorySectionIndex(vector_size=2)

    def make_version(repository_name: str) -> DocumentVersion:
        repository = RepositoryKey(host="github", external_id=1, full_name=repository_name)
        document = DocumentKey(name="docs/prd.md", repository=repository)
        return DocumentVersion(document=document, version_number=1)

    sections = [make_section("p-0000", [1.0, 0.0])]
    index.save_sections(LOCAL_TENANT_ID, make_version("org/old-name"), MODEL, sections)

    assert find_anchor_ids(index, version=make_version("org/new-name")) == ["p-0000"]


def test_the_same_path_in_two_repositories_is_two_documents():
    index = InMemorySectionIndex(vector_size=2)

    def make_version(repository_id: int) -> DocumentVersion:
        repository = RepositoryKey(host="github", external_id=repository_id, full_name="org/name")
        document = DocumentKey(name="docs/prd.md", repository=repository)
        return DocumentVersion(document=document, version_number=1)

    index.save_sections(
        LOCAL_TENANT_ID, make_version(1), MODEL, [make_section("p-0001", [1.0, 0.0])]
    )
    index.save_sections(
        LOCAL_TENANT_ID, make_version(2), MODEL, [make_section("p-0002", [1.0, 0.0])]
    )

    assert find_anchor_ids(index, version=make_version(1)) == ["p-0001"]
    assert find_anchor_ids(index, version=make_version(2)) == ["p-0002"]


def test_the_model_key_comes_from_the_embedder():
    embedder = FakeEmbedder(model_name="some/model", model_revision="abc123")

    assert EmbeddingModelKey.from_embedder(embedder) == EmbeddingModelKey(
        name="some/model", revision="abc123"
    )


# --- A switch of the embedder -------------------------------------------------------------------


def test_after_a_switch_of_the_embedder_the_old_vectors_are_not_used_and_the_run_says_so(caplog):
    local_embedder = FakeEmbedder(vector_size=8, model_name="BAAI/bge-m3", model_revision="abc123")
    cloud_embedder = FakeEmbedder(
        vector_size=8, model_name="cloudflare:@cf/baai/bge-m3", model_revision="cloudflare-2026-12"
    )
    index = InMemorySectionIndex(vector_size=8)
    text = "The discount is capped at 50 percent."
    [vector] = local_embedder.embed([text])
    index.save_sections(
        LOCAL_TENANT_ID,
        VERSION,
        EmbeddingModelKey.from_embedder(local_embedder),
        [make_section("p-0000", vector, text)],
    )

    with caplog.at_level(logging.WARNING):
        found_by_cloud = search_sections(index, cloud_embedder, LOCAL_TENANT_ID, VERSION, text, 5)
    found_locally = search_sections(index, local_embedder, LOCAL_TENANT_ID, VERSION, text, 5)

    # The same text gives the same fake vector in both, so only the model key keeps them apart.
    assert found_by_cloud == []
    assert "pricing v1 has no sections embedded with cloudflare:@cf/baai/bge-m3" in caplog.text
    assert [section.anchor_id for section in found_locally] == ["p-0000"]


# --- Sections that are stored already -----------------------------------------------------------


def test_has_sections_is_true_only_for_the_stored_version_model_and_cutter():
    index = InMemorySectionIndex(vector_size=2)
    index.save_sections(LOCAL_TENANT_ID, VERSION, MODEL, [make_section("p-0000", [1.0, 0.0])])

    assert index.has_sections(LOCAL_TENANT_ID, VERSION, MODEL)
    assert not index.has_sections("other", VERSION, MODEL)
    for changed_version in ({"version_number": 2}, {"cutter_version": 99}):
        other_version = VERSION.model_copy(update=changed_version)
        assert not index.has_sections(LOCAL_TENANT_ID, other_version, MODEL)
    other_revision = EmbeddingModelKey(name=MODEL.name, revision="revision-2")
    assert not index.has_sections(LOCAL_TENANT_ID, VERSION, other_revision)
