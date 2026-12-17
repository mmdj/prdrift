"""Tests for the embedding step of an ingest: once per version, with a ledger entry."""

import logging

import pytest

from prdrift.adapters.retrieval.in_memory_section_index import InMemorySectionIndex
from prdrift.application.accounting import (
    LOCAL_TENANT_ID,
    JsonLinesLedger,
    LedgerEntry,
    read_ledger,
)
from prdrift.application.embed_sections import SectionStorage, embed_new_sections
from prdrift.application.embedder import (
    BadVectorError,
    EmbeddingServiceError,
    EmbeddingsNotInstalledError,
)
from prdrift.application.section_index import DocumentVersion, EmbeddingModelKey, search_sections
from prdrift.application.snapshot_store import DocumentKey
from prdrift.domain.models import Snapshot
from prdrift.domain.snapshot import build_markdown_anchors, compute_sha256
from tests.fakes import FakeEmbedder

MARKDOWN = "# Pricing\n\nPrices are in euro.\n\n## Discounts\n\nAt most 50%.\n"
SECTION_TEXTS = ["Pricing\n\nPrices are in euro.", "Pricing > Discounts\n\nAt most 50%."]
VERSION = DocumentVersion(document=DocumentKey(name="pricing"), version_number=1)


class FailingEmbedder(FakeEmbedder):
    """An embedder whose every call raises the given error."""

    def __init__(self, error):
        super().__init__()
        self.error = error

    def embed(self, texts):
        raise self.error


class UnknownRevisionEmbedder(FakeEmbedder):
    """A model from a local folder: it has no commit hash, so its vectors cannot be stored."""

    @property
    def model_revision(self):
        raise ValueError("the model has no known revision")


class UpdatedModelEmbedder(FakeEmbedder):
    """A model whose new weights came out between the question for its revision and its load."""

    def embed(self, texts):
        self.revision = "new-revision"
        return super().embed(texts)


def make_snapshot(markdown=MARKDOWN):
    content_hash = compute_sha256(markdown.encode())
    return Snapshot(
        source_kind="markdown",
        source_name="pricing.md",
        source_hash=content_hash,
        content_hash=content_hash,
        markdown=markdown,
        anchors=build_markdown_anchors(markdown),
        comments=(),
    )


@pytest.fixture
def ledger_path(tmp_path):
    return tmp_path / "ledger.jsonl"


@pytest.fixture
def embed(ledger_path):
    """Return a function that runs the step and returns the ledger entries of the run."""

    def run(index, embedder, version=VERSION, snapshot=None):
        run_entries: list[LedgerEntry] = []
        embed_new_sections(
            snapshot or make_snapshot(),
            version,
            SectionStorage(section_index=index, embedder=embedder),
            run_id="run-1",
            run_entries=run_entries,
            ledger=JsonLinesLedger(ledger_path),
            tenant_id=LOCAL_TENANT_ID,
        )
        return run_entries

    return run


def test_a_new_version_is_embedded_and_found(embed, ledger_path):
    index = InMemorySectionIndex(vector_size=8)
    embedder = FakeEmbedder()

    run_entries = embed(index, embedder)

    assert embedder.calls == [SECTION_TEXTS]
    found = search_sections(index, embedder, LOCAL_TENANT_ID, VERSION, SECTION_TEXTS[1], limit=1)
    assert [(section.anchor_id, section.text) for section in found] == [
        ("p-0002", SECTION_TEXTS[1])
    ]
    [entry] = run_entries
    assert (entry.run_id, entry.call_kind, entry.text_count) == ("run-1", "embedding", 2)
    assert read_ledger(ledger_path) == run_entries


def test_the_same_version_embeds_nothing_the_second_time(embed):
    index = InMemorySectionIndex(vector_size=8)
    embedder = FakeEmbedder()
    embed(index, embedder)

    assert embed(index, embedder) == []
    assert len(embedder.calls) == 1


@pytest.mark.parametrize(
    ("embedder", "version"),
    [
        (FakeEmbedder(), VERSION.model_copy(update={"version_number": 2})),
        (FakeEmbedder(), VERSION.model_copy(update={"cutter_version": 99})),
        (FakeEmbedder(model_revision="new-revision"), VERSION),
        (FakeEmbedder(model_name="other-model"), VERSION),
    ],
    ids=["next version", "new cutter", "new model revision", "other model"],
)
def test_what_changes_the_vectors_embeds_again(embed, embedder, version):
    index = InMemorySectionIndex(vector_size=8)
    embed(index, FakeEmbedder())

    embed(index, embedder, version=version)

    assert embedder.calls == [SECTION_TEXTS]


def test_a_document_without_text_calls_no_embedder(embed):
    embedder = FakeEmbedder()

    assert embed(InMemorySectionIndex(vector_size=8), embedder, snapshot=make_snapshot("\n")) == []
    assert embedder.calls == []


@pytest.mark.parametrize(
    "error",
    [
        EmbeddingServiceError("the service is busy"),
        EmbeddingsNotInstalledError("install the optional group"),
        BadVectorError("a vector contains NaN"),
        OSError("cannot read the model files"),
    ],
    ids=["service down", "not installed", "bad vector", "broken model files"],
)
def test_a_failed_embedder_is_a_warning_and_the_next_ingest_tries_again(
    embed, ledger_path, caplog, error
):
    index = InMemorySectionIndex(vector_size=8)

    with caplog.at_level(logging.WARNING):
        embed(index, FailingEmbedder(error))

    assert "pricing v1: its sections are not embedded" in caplog.text
    assert f"{type(error).__name__}: {error}" in caplog.text
    # The failed request may have cost money, so it is in the ledger.
    [entry] = read_ledger(ledger_path)
    assert (entry.ok, entry.error_type) == (False, type(error).__name__)

    embedder = FakeEmbedder()
    embed(index, embedder)
    assert embedder.calls == [SECTION_TEXTS]


def test_a_model_without_a_known_revision_is_a_warning_too(embed, ledger_path, caplog):
    with caplog.at_level(logging.WARNING):
        embed(InMemorySectionIndex(vector_size=8), UnknownRevisionEmbedder())

    assert "ValueError: the model has no known revision" in caplog.text
    # Nothing was sent to a model, so there is nothing to count.
    assert not ledger_path.exists()


def test_a_database_error_is_not_hidden(embed):
    class BrokenIndex(InMemorySectionIndex):
        def save_sections(self, *arguments):
            raise RuntimeError("the database is down")

    with pytest.raises(RuntimeError, match="the database is down"):
        embed(BrokenIndex(vector_size=8), FakeEmbedder())


def test_the_sections_are_stored_under_the_revision_that_made_their_vectors(embed):
    index = InMemorySectionIndex(vector_size=8)
    embedder = UpdatedModelEmbedder(model_revision="old-revision")

    embed(index, embedder)

    def has_revision(revision):
        model = EmbeddingModelKey(name=embedder.model_name, revision=revision)
        return index.has_sections(LOCAL_TENANT_ID, VERSION, model)

    assert has_revision("new-revision")
    assert not has_revision("old-revision")


def test_a_line_padded_with_thousands_of_spaces_does_not_stop_the_ingest(embed, caplog):
    embedder = FakeEmbedder()
    padded_row = "| price |" + " " * 9000 + "| 10 |\n"
    index = InMemorySectionIndex(vector_size=8)

    embed(index, embedder, snapshot=make_snapshot(padded_row))

    assert index.has_sections(LOCAL_TENANT_ID, VERSION, EmbeddingModelKey.from_embedder(embedder))
    assert "not embedded" not in caplog.text
