import pytest

from prdrift.domain.cost import (
    check_embedding_price_is_known,
    check_price_is_known,
    compute_cost_usd,
    compute_embedding_cost_usd,
    format_cost,
    is_free_call,
)


@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-opus-5-6"])
def test_opus_tokens_cost_their_input_and_output_price(model):
    assert compute_cost_usd("anthropic", model, 1_000_000, 0) == 4.0
    assert compute_cost_usd("anthropic", model, 0, 1_000_000) == 20.0


def test_input_and_output_tokens_are_priced_separately():
    # 2000 input tokens at $2/M + 500 output tokens at $10/M = 0.004 + 0.005.
    cost = compute_cost_usd("anthropic", "claude-sonnet-5-5", 2_000, 500)

    assert cost == pytest.approx(0.009)


def test_free_provider_has_no_cost():
    assert compute_cost_usd("groq", "openai/gpt-oss-20b", 1_000, 200) is None


def test_missing_token_counts_give_no_cost():
    assert compute_cost_usd("anthropic", "claude-opus-5-5", None, None) is None


def test_unknown_anthropic_model_raises():
    with pytest.raises(ValueError, match="No price for anthropic/claude-opus-9"):
        compute_cost_usd("anthropic", "claude-opus-9", 1_000, 200)


def test_free_provider_needs_no_price():
    check_price_is_known("ollama", "any-local-model")


@pytest.mark.parametrize("provider", ["ollama", "ollama-openai"])
def test_a_local_ollama_model_is_free(provider):
    assert compute_cost_usd(provider, "granite4.2:8b", 1_000, 200) is None


@pytest.mark.parametrize(
    ("provider", "model", "expected_cost"),
    [
        # 1M input tokens at the input price plus 1M output tokens at the output price.
        ("ollama", "gemma4:cloud", 0.14 + 0.40),
        ("ollama-openai", "gemma4:cloud", 0.14 + 0.40),
        ("ollama", "gpt-oss:20b-cloud", 0.07 + 0.30),
    ],
)
def test_an_ollama_cloud_model_is_priced(provider, model, expected_cost):
    cost = compute_cost_usd(provider, model, 1_000_000, 1_000_000)

    assert cost == pytest.approx(expected_cost)


def test_an_ollama_cloud_model_without_a_price_stops_before_the_call():
    # A paid call must never pass as free: an unknown cloud model fails like an unknown paid one.
    with pytest.raises(ValueError, match="No price for ollama/deepseek-v4-pro:cloud"):
        check_price_is_known("ollama", "deepseek-v4-pro:cloud")


def test_one_million_tokens_on_voyage_4_cost_its_input_price():
    cost = compute_embedding_cost_usd("voyage", "voyage:voyage-4", 1_000_000)

    assert cost == pytest.approx(0.06)


def test_a_paid_embedding_model_without_a_price_stops_and_is_named():
    with pytest.raises(ValueError, match="No price for voyage/voyage:voyage-9"):
        check_embedding_price_is_known("voyage", "voyage:voyage-9")


@pytest.mark.parametrize("provider", ["local", "cloudflare"])
def test_local_and_free_embedding_models_need_no_price(provider):
    check_embedding_price_is_known(provider, "any-model")


def test_cloudflare_and_groq_are_free_for_any_model():
    assert is_free_call("cloudflare", "@cf/openai/gpt-oss-120b")
    assert is_free_call("groq", "openai/gpt-oss-20b")
    assert not is_free_call("anthropic", "claude-opus-5-5")


@pytest.mark.parametrize(
    ("cost_usd", "provider", "model", "expected"),
    [
        (0.0084, "anthropic", "claude-opus-5-5", "cost $0.0084"),
        (None, "cloudflare", "@cf/openai/gpt-oss-120b", "cost n/a (free provider)"),
        (None, "ollama", "granite4.2:8b", "cost n/a (free provider)"),
        # Paid calls whose token counts the server did not send: never "free".
        (None, "ollama-openai", "gemma4:cloud", "cost unknown"),
        (None, "anthropic", "claude-opus-5-5", "cost unknown"),
    ],
)
def test_cost_words_tell_free_from_unknown(cost_usd, provider, model, expected):
    assert format_cost(cost_usd, provider, model) == expected
