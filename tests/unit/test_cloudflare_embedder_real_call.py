"""One real request to Cloudflare Workers AI; runs only by hand: uv run --env-file .env pytest -m real_cloud.

It uses the account's free daily allowance (a few tokens) and the network, so it never runs in CI
or by default (ADR-0023). Run it after a change of the Cloudflare embedder or its model.
"""

import os

import pytest
from pydantic import SecretStr

from prdrift.adapters.retrieval.cloudflare_embedder import QWEN3_ON_CLOUDFLARE, CloudflareEmbedder
from prdrift.application.embedder import cosine_similarity

pytestmark = pytest.mark.real_cloud

# Read when the module is imported: the autouse fixture of conftest.py removes every provider key
# before each test, so that no other test can reach a real service by accident.
API_TOKEN = os.environ.get("PRDRIFT_CLOUDFLARE_API_TOKEN")
ACCOUNT_ID = os.environ.get("PRDRIFT_CLOUDFLARE_ACCOUNT_ID")


@pytest.fixture
def embedder():
    api_token = API_TOKEN
    account_id = ACCOUNT_ID
    if not api_token or not account_id:
        pytest.skip("PRDRIFT_CLOUDFLARE_API_TOKEN and PRDRIFT_CLOUDFLARE_ACCOUNT_ID are not set")
    with CloudflareEmbedder(SecretStr(api_token), account_id) as cloudflare_embedder:
        yield cloudflare_embedder


def test_a_real_request_returns_close_vectors_for_a_translation_and_counts_tokens(embedder):
    english = "The discount is capped at 50 percent."
    # The same sentence in Hebrew.
    hebrew = "\u05d4\u05d4\u05e0\u05d7\u05d4 \u05de\u05d5\u05d2\u05d1\u05dc\u05ea \u05dc-50 \u05d0\u05d7\u05d5\u05d6."
    unrelated = "Upload a profile photo from the settings page."

    embedded = embedder.embed_and_count([english, hebrew, unrelated])

    english_vector, hebrew_vector, unrelated_vector = embedded.vectors
    assert len(english_vector) == 1024
    assert cosine_similarity(english_vector, hebrew_vector) > cosine_similarity(
        english_vector, unrelated_vector
    )
    assert embedded.usage.text_count == 3
    assert embedded.usage.input_tokens is not None and embedded.usage.input_tokens > 0
    assert embedded.usage.token_count_note is None


def test_a_real_qwen3_request_finds_the_code_of_a_requirement():
    api_token = API_TOKEN
    account_id = ACCOUNT_ID
    if not api_token or not account_id:
        pytest.skip("PRDRIFT_CLOUDFLARE_API_TOKEN and PRDRIFT_CLOUDFLARE_ACCOUNT_ID are not set")
    requirement = "The discount is capped at 50 percent."
    implementing_code = (
        "def cap_discount(price, percent):\n    return price * min(percent, 50) / 100"
    )
    unrelated_code = "def upload_profile_photo(user, image):\n    storage.save(user.id, image)"

    with (
        CloudflareEmbedder(
            SecretStr(api_token), account_id, model=QWEN3_ON_CLOUDFLARE, text_role="query"
        ) as query_embedder,
        CloudflareEmbedder(
            SecretStr(api_token), account_id, model=QWEN3_ON_CLOUDFLARE, text_role="passage"
        ) as code_embedder,
    ):
        [query_vector] = query_embedder.embed([requirement])
        implementing_vector, unrelated_vector = code_embedder.embed(
            [implementing_code, unrelated_code]
        )

    assert len(query_vector) == 1024
    assert cosine_similarity(query_vector, implementing_vector) > cosine_similarity(
        query_vector, unrelated_vector
    )
