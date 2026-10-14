import pytest

from prdrift.domain.cost import check_price_is_known, compute_cost_usd


def test_one_million_input_tokens_on_opus_cost_its_input_price():
    assert compute_cost_usd("anthropic", "claude-opus-5-5", 1_000_000, 0) == 4.0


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
