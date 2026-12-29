"""What the Cloudflare models cost after the free daily allowance.

The product writes no price for them, because this account pays nothing: over the allowance its calls
are refused. A real customer would pay, so the page shows the list price.
"""

# US dollars per one million tokens: input, output. Read 2026-12-29 at
# developers.cloudflare.com/workers-ai/platform/pricing.
LIST_PRICES_USD_PER_MILLION_TOKENS = {
    "@cf/openai/gpt-oss-120b": (0.35, 0.75),
    "@cf/openai/gpt-oss-20b": (0.20, 0.30),
    "@cf/zai-org/glm-4.7-flash": (0.06, 0.40),
}


def compute_list_price(model: str, input_tokens: int, output_tokens: int) -> float | None:
    """Return the price of the tokens in US dollars; None for a model that is not in the list."""
    prices = LIST_PRICES_USD_PER_MILLION_TOKENS.get(model)
    if prices is None:
        return None
    input_price, output_price = prices
    return (input_tokens * input_price + output_tokens * output_price) / 1_000_000
