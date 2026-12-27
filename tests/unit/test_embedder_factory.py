"""Tests for choosing the code search embedders: PRDRIFT_CODE_SEARCH_MODE (ADR-0025)."""

import pytest

from prdrift.adapters.retrieval.cloudflare_embedder import (
    CLOUDFLARE_MODEL_NAME,
    QWEN3_CLOUDFLARE_MODEL_NAME,
    QWEN3_MAX_TEXT_BYTES,
    CloudflareEmbedder,
)
from prdrift.adapters.retrieval.factory import check_code_search_settings, make_search_embedders
from prdrift.adapters.retrieval.voyage_embedder import VoyageEmbedder
from prdrift.application.embedder import SearchEmbedders
from prdrift.domain.cost import PRICES_USD_PER_MILLION_TOKENS
from tests.fakes import FakeEmbedder

API_TOKEN = "test-token-not-real-0123456789"
VOYAGE_KEY = "voyage-key-not-real-0123456789"
ACCOUNT_ID = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def no_embedder_settings(monkeypatch):
    for variable in (
        "PRDRIFT_CLOUDFLARE_API_TOKEN",
        "PRDRIFT_CLOUDFLARE_ACCOUNT_ID",
        "PRDRIFT_CODE_SEARCH_MODE",
        "PRDRIFT_VOYAGE_API_KEY",
    ):
        monkeypatch.delenv(variable, raising=False)
    return monkeypatch


# --- The code search embedders of each mode -----------------------------------------------------


def set_cloudflare_keys(monkeypatch):
    monkeypatch.setenv("PRDRIFT_CLOUDFLARE_API_TOKEN", API_TOKEN)
    monkeypatch.setenv("PRDRIFT_CLOUDFLARE_ACCOUNT_ID", ACCOUNT_ID)


def test_the_free_mode_is_the_default_and_searches_with_qwen3_on_cloudflare(no_embedder_settings):
    set_cloudflare_keys(no_embedder_settings)

    search_embedders = make_search_embedders()

    query_embedder = search_embedders.query_embedder
    passage_embedder = search_embedders.passage_embedder
    assert isinstance(query_embedder, CloudflareEmbedder)
    assert isinstance(passage_embedder, CloudflareEmbedder)
    assert query_embedder.model_name == QWEN3_CLOUDFLARE_MODEL_NAME
    assert passage_embedder.model_name == QWEN3_CLOUDFLARE_MODEL_NAME
    assert (query_embedder.text_role, passage_embedder.text_role) == ("query", "passage")
    assert passage_embedder.max_text_bytes == QWEN3_MAX_TEXT_BYTES
    search_embedders.close()
    assert query_embedder.http_client.is_closed
    assert passage_embedder.http_client.is_closed


def test_the_paid_mode_searches_with_voyage_4_and_one_shared_pacer(no_embedder_settings):
    no_embedder_settings.setenv("PRDRIFT_CODE_SEARCH_MODE", "paid")
    no_embedder_settings.setenv("PRDRIFT_VOYAGE_API_KEY", VOYAGE_KEY)

    search_embedders = make_search_embedders()

    query_embedder = search_embedders.query_embedder
    passage_embedder = search_embedders.passage_embedder
    assert isinstance(query_embedder, VoyageEmbedder)
    assert isinstance(passage_embedder, VoyageEmbedder)
    assert query_embedder.model_name == passage_embedder.model_name == "voyage:voyage-4"
    assert (query_embedder.text_role, passage_embedder.text_role) == ("query", "passage")
    assert query_embedder.pacer is passage_embedder.pacer
    search_embedders.close()


def test_the_two_modes_never_share_a_model_name(no_embedder_settings):
    set_cloudflare_keys(no_embedder_settings)
    no_embedder_settings.setenv("PRDRIFT_VOYAGE_API_KEY", VOYAGE_KEY)
    free_embedders = make_search_embedders()
    no_embedder_settings.setenv("PRDRIFT_CODE_SEARCH_MODE", "paid")
    paid_embedders = make_search_embedders()

    model_names = {
        free_embedders.passage_embedder.model_name,
        paid_embedders.passage_embedder.model_name,
        CLOUDFLARE_MODEL_NAME,
    }

    # Qwen3, voyage-4 and bge-m3 on Cloudflare: three names, so no vector is compared across.
    assert len(model_names) == 3
    free_embedders.close()
    paid_embedders.close()


def test_the_paid_mode_without_a_key_stops_at_start_with_one_line(no_embedder_settings):
    no_embedder_settings.setenv("PRDRIFT_CODE_SEARCH_MODE", "paid")
    # The Cloudflare keys do not stand in for the Voyage key.
    set_cloudflare_keys(no_embedder_settings)

    with pytest.raises(ValueError) as caught:
        check_code_search_settings()
    message = str(caught.value)
    assert message.startswith("PRDRIFT_CODE_SEARCH_MODE=paid: ")
    assert "PRDRIFT_VOYAGE_API_KEY" in message
    assert "\n" not in message


def test_the_paid_mode_without_a_price_for_its_model_stops_at_start(no_embedder_settings):
    no_embedder_settings.setenv("PRDRIFT_CODE_SEARCH_MODE", "paid")
    no_embedder_settings.setenv("PRDRIFT_VOYAGE_API_KEY", VOYAGE_KEY)
    no_embedder_settings.delitem(PRICES_USD_PER_MILLION_TOKENS, ("voyage", "voyage:voyage-4"))

    with pytest.raises(ValueError) as caught:
        check_code_search_settings()
    message = str(caught.value)
    assert message.startswith("PRDRIFT_CODE_SEARCH_MODE=paid: No price for voyage/voyage:voyage-4")
    assert VOYAGE_KEY not in message


@pytest.mark.parametrize(
    "missing_variable", ["PRDRIFT_CLOUDFLARE_API_TOKEN", "PRDRIFT_CLOUDFLARE_ACCOUNT_ID"]
)
def test_the_free_mode_without_a_cloudflare_key_stops_with_one_line(
    no_embedder_settings, missing_variable
):
    set_cloudflare_keys(no_embedder_settings)
    no_embedder_settings.delenv(missing_variable)

    with pytest.raises(ValueError) as caught:
        make_search_embedders()
    message = str(caught.value)
    assert message.startswith("PRDRIFT_CODE_SEARCH_MODE=free: ")
    assert missing_variable in message
    assert API_TOKEN not in message


def test_the_free_mode_starts_without_cloudflare_keys(no_embedder_settings):
    assert check_code_search_settings() == "free"


def test_an_unknown_code_search_mode_stops_with_one_line(no_embedder_settings):
    no_embedder_settings.setenv("PRDRIFT_CODE_SEARCH_MODE", "cheap")

    with pytest.raises(ValueError, match="PRDRIFT_CODE_SEARCH_MODE must be free or paid"):
        check_code_search_settings()


def test_a_search_pair_of_two_models_is_refused():
    with pytest.raises(ValueError, match="must be one model"):
        SearchEmbedders(
            query_embedder=FakeEmbedder(model_name="first-model"),
            passage_embedder=FakeEmbedder(model_name="second-model"),
        )
