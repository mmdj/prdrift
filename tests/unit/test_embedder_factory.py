"""Tests for choosing the embedder with PRDRIFT_EMBEDDER (ADR-0023 point 1)."""

import pytest

from prdrift import config
from prdrift.adapters.retrieval.cloudflare_embedder import CloudflareEmbedder
from prdrift.adapters.retrieval.factory import (
    check_embedder_settings,
    make_embedder,
    make_section_storage,
)
from prdrift.adapters.retrieval.sentence_transformers_embedder import SentenceTransformersEmbedder
from prdrift.adapters.storage.postgres_section_index import PostgresSectionIndex

API_TOKEN = "test-token-not-real-0123456789"
ACCOUNT_ID = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def no_embedder_settings(monkeypatch):
    for variable in (
        "PRDRIFT_EMBEDDER",
        "PRDRIFT_CLOUDFLARE_API_TOKEN",
        "PRDRIFT_CLOUDFLARE_ACCOUNT_ID",
    ):
        monkeypatch.delenv(variable, raising=False)
    return monkeypatch


def test_the_local_model_is_the_default(no_embedder_settings):
    embedder = make_embedder()

    assert isinstance(embedder, SentenceTransformersEmbedder)
    assert embedder.provider == "local"


def test_cloudflare_is_chosen_by_name(no_embedder_settings):
    no_embedder_settings.setenv("PRDRIFT_EMBEDDER", "cloudflare")
    no_embedder_settings.setenv("PRDRIFT_CLOUDFLARE_API_TOKEN", API_TOKEN)
    no_embedder_settings.setenv("PRDRIFT_CLOUDFLARE_ACCOUNT_ID", ACCOUNT_ID)

    embedder = make_embedder()

    assert isinstance(embedder, CloudflareEmbedder)
    assert embedder.provider == "cloudflare"


def test_an_unknown_embedder_stops_with_one_line(no_embedder_settings):
    no_embedder_settings.setenv("PRDRIFT_EMBEDDER", "openai")

    with pytest.raises(ValueError, match="PRDRIFT_EMBEDDER must be local or cloudflare") as caught:
        check_embedder_settings()
    assert "\n" not in str(caught.value)


@pytest.mark.parametrize(
    "missing_variable", ["PRDRIFT_CLOUDFLARE_API_TOKEN", "PRDRIFT_CLOUDFLARE_ACCOUNT_ID"]
)
def test_cloudflare_without_one_of_its_keys_stops_with_one_line(
    no_embedder_settings, missing_variable
):
    no_embedder_settings.setenv("PRDRIFT_EMBEDDER", "cloudflare")
    no_embedder_settings.setenv("PRDRIFT_CLOUDFLARE_API_TOKEN", API_TOKEN)
    no_embedder_settings.setenv("PRDRIFT_CLOUDFLARE_ACCOUNT_ID", ACCOUNT_ID)
    no_embedder_settings.delenv(missing_variable)

    with pytest.raises(ValueError) as caught:
        make_embedder()
    message = str(caught.value)
    assert message.startswith("PRDRIFT_EMBEDDER=cloudflare: ")
    assert missing_variable in message
    assert API_TOKEN not in message
    assert "\n" not in message


def test_an_empty_setting_means_the_default(no_embedder_settings):
    no_embedder_settings.setenv("PRDRIFT_EMBEDDER", "")

    assert check_embedder_settings() == "local"


def test_every_embedder_can_be_closed_through_the_port(no_embedder_settings):
    local_embedder = make_embedder()
    no_embedder_settings.setenv("PRDRIFT_EMBEDDER", "cloudflare")
    no_embedder_settings.setenv("PRDRIFT_CLOUDFLARE_API_TOKEN", API_TOKEN)
    no_embedder_settings.setenv("PRDRIFT_CLOUDFLARE_ACCOUNT_ID", ACCOUNT_ID)
    cloud_embedder = make_embedder()
    assert isinstance(cloud_embedder, CloudflareEmbedder)

    local_embedder.close()
    cloud_embedder.close()

    assert cloud_embedder.http_client.is_closed


# --- Where the embedded sections go -------------------------------------------------------------


def test_file_storage_embeds_no_sections(no_embedder_settings):
    assert make_section_storage("files") is None


def test_postgres_storage_gets_the_index_and_the_chosen_embedder(no_embedder_settings):
    no_embedder_settings.setattr(
        config, "DATABASE_URL", "postgresql+psycopg://prdrift:secret@127.0.0.1:1/prdrift"
    )

    section_storage = make_section_storage("postgres")

    assert section_storage is not None
    assert isinstance(section_storage.section_index, PostgresSectionIndex)
    assert isinstance(section_storage.embedder, SentenceTransformersEmbedder)
    assert section_storage.embedder.text_role == "passage"
