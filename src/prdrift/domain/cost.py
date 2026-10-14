"""Money cost of one LLM call, from its token counts. Pure: no I/O, no SDK."""

TOKENS_PER_MILLION = 1_000_000

# US dollars per one million tokens: (input price, output price), keyed by (provider, model).
# Prices checked on 2026-10-14 at the Anthropic pricing page
# (https://platform.claude.com/docs/en/about-claude/pricing). Thinking tokens are billed as output.
# Prompt-cache prices are not here yet: we send no cache_control, so every input token is a base one.
PRICES_USD_PER_MILLION_TOKENS: dict[tuple[str, str], tuple[float, float]] = {
    ("anthropic", "claude-opus-5-5"): (4.00, 20.00),
    ("anthropic", "claude-sonnet-5-5"): (2.00, 10.00),
    ("anthropic", "claude-haiku-4-5"): (1.00, 5.00),
}

# Providers we use without paying (local Ollama, Ollama cloud and Groq free tiers). Their cost is
# None, not 0.0: "free" must not look like a measured price in cost tables (ADR-0003 §5).
FREE_PROVIDERS = {"ollama", "ollama-openai", "groq"}


def check_price_is_known(provider: str, model: str) -> None:
    """Raise ValueError if a paid provider's model has no price; free providers always pass."""
    if provider in FREE_PROVIDERS:
        return
    if (provider, model) not in PRICES_USD_PER_MILLION_TOKENS:
        # Fail fast: a silent None would hide paid calls from every cost table.
        raise ValueError(
            f"No price for {provider}/{model}: add it to PRICES_USD_PER_MILLION_TOKENS in domain/cost.py"
        )


def compute_cost_usd(
    provider: str, model: str, input_tokens: int | None, output_tokens: int | None
) -> float | None:
    """Return the cost of one call in US dollars; None for a free provider or unknown token counts."""
    if provider in FREE_PROVIDERS:
        return None
    check_price_is_known(provider, model)
    if input_tokens is None or output_tokens is None:
        return None
    input_price, output_price = PRICES_USD_PER_MILLION_TOKENS[(provider, model)]
    return (input_tokens * input_price + output_tokens * output_price) / TOKENS_PER_MILLION
