"""Money cost of LLM calls and embeddings, from their token counts. Pure: no I/O, no SDK."""

from pydantic import BaseModel

TOKENS_PER_MILLION = 1_000_000

# US dollars per one million tokens: (input price, output price), keyed by (provider, model).
# Prices checked on 2026-10-14 at the Anthropic pricing page, claude-opus-5-6 on 2026-12-28,
# claude-sonnet-5-6 and claude-haiku-5-5 on 2026-12-29
# (https://platform.claude.com/docs/en/about-claude/pricing). Haiku 5.5 costs five times more for a
# prompt over 100,000 tokens. Not modelled: a diff of 200,000 characters is about 60,000 tokens.
# Thinking tokens are billed as output.
# Prompt-cache prices are not here yet: we send no cache_control, so every input token is a base one.
# Ollama cloud models: prices checked on 2026-11-20 at https://ollama.com/pricing, where "gemma4" is
# the model we run as "gemma4:cloud" and "gpt-oss:20b" the one we run as "gpt-oss:20b-cloud". The
# same model costs the same through Ollama's native API ("ollama") and its OpenAI-compatible one
# ("ollama-openai"). Ollama's cheaper cached-input price is ignored, so the cost is an upper bound.
# Voyage AI: price checked on 2026-12-27 at https://docs.voyageai.com/docs/pricing. An embedding
# has no output tokens, so its output price is 0. The first 200 million tokens of an account are
# free; we do not know how many are left, so the cost is the list price, an upper bound too.
PRICES_USD_PER_MILLION_TOKENS: dict[tuple[str, str], tuple[float, float]] = {
    ("anthropic", "claude-opus-5-6"): (4.00, 20.00),
    ("anthropic", "claude-opus-5-5"): (4.00, 20.00),
    ("anthropic", "claude-sonnet-5-6"): (2.00, 10.00),
    ("anthropic", "claude-sonnet-5-5"): (2.00, 10.00),
    ("anthropic", "claude-haiku-5-5"): (0.10, 0.50),
    ("anthropic", "claude-haiku-4-5"): (1.00, 5.00),
    ("ollama", "gemma4:cloud"): (0.14, 0.40),
    ("ollama-openai", "gemma4:cloud"): (0.14, 0.40),
    ("ollama", "gpt-oss:20b-cloud"): (0.07, 0.30),
    ("ollama-openai", "gpt-oss:20b-cloud"): (0.07, 0.30),
    ("voyage", "voyage:voyage-4"): (0.06, 0.0),
}

# Providers whose every model is free for us. A free call's cost is None, not 0.0: "free" must not
# look like a measured price in cost tables (ADR-0003 §5).
# Cloudflare is free because the account is on the Workers Free plan: requests over the 10,000
# Neurons a day are refused, not billed. On the Workers Paid plan they are billed ($0.011 per 1,000
# Neurons), and cloudflare must leave this set and get prices, embeddings included:
# ("cloudflare", "cloudflare:@cf/baai/bge-m3") costs $0.012 per million input tokens (ADR-0023).
FREE_PROVIDERS = {"groq", "cloudflare"}
# Ollama runs local models on this computer (free) and cloud models on its servers, paid per token
# from usage credits since late 2026. A cloud model's name ends with one of these suffixes.
OLLAMA_PROVIDERS = {"ollama", "ollama-openai"}
OLLAMA_CLOUD_MODEL_SUFFIXES = (":cloud", "-cloud")
# The provider name of an embedding model that runs on this machine (ADR-0023).
LOCAL_EMBEDDING_PROVIDER = "local"


def is_free_call(provider: str, model: str) -> bool:
    """True if a call to this provider and model costs nothing: a free provider or a local model."""
    if provider in FREE_PROVIDERS:
        return True
    is_local_ollama_model = provider in OLLAMA_PROVIDERS and not model.endswith(
        OLLAMA_CLOUD_MODEL_SUFFIXES
    )
    return is_local_ollama_model


def check_price_is_known(provider: str, model: str) -> None:
    """Raise ValueError if a paid call has no price; free calls always pass."""
    if is_free_call(provider, model):
        return
    if (provider, model) not in PRICES_USD_PER_MILLION_TOKENS:
        # Fail fast: a silent None would hide paid calls from every cost table.
        raise ValueError(
            f"No price for {provider}/{model}: add it to PRICES_USD_PER_MILLION_TOKENS in domain/cost.py"
        )


def compute_cost_usd(
    provider: str, model: str, input_tokens: int | None, output_tokens: int | None
) -> float | None:
    """Return the cost of one call in US dollars; None for a free call or unknown token counts."""
    if is_free_call(provider, model):
        return None
    check_price_is_known(provider, model)
    if input_tokens is None or output_tokens is None:
        return None
    input_price, output_price = PRICES_USD_PER_MILLION_TOKENS[(provider, model)]
    return (input_tokens * input_price + output_tokens * output_price) / TOKENS_PER_MILLION


def check_embedding_price_is_known(provider: str, model: str) -> None:
    """Raise ValueError if a paid embedding model has no price; the local model always passes."""
    if provider != LOCAL_EMBEDDING_PROVIDER:
        check_price_is_known(provider, model)


def compute_embedding_cost_usd(provider: str, model: str, input_tokens: int | None) -> float | None:
    """Return the cost of a run's embeddings: 0.0 on this machine, else as for an LLM call.

    An embedding call has input tokens only. The local model runs on our own CPU, so it costs
    nothing per token, and 0.0 is a real price there, not "free provider" (ADR-0023 point 8).
    """
    if provider == LOCAL_EMBEDDING_PROVIDER:
        return 0.0
    return compute_cost_usd(provider, model, input_tokens, 0)


class EmbeddingCost(BaseModel, frozen=True):
    """What a run's embeddings cost, shown apart from its LLM calls (ADR-0023 point 8)."""

    provider: str
    model: str
    # 0.0 for the local model; None on a free plan or when nobody counted the tokens.
    cost_usd: float | None


def format_embedding_cost(embedding_cost: EmbeddingCost) -> str:
    """Return "embeddings `local/BAAI/bge-m3` cost $0.0000" for a PR comment footer.

    The model name goes in backticks: GitHub would read the "@cf" of a Cloudflare model as a
    mention of a user and notify them.
    """
    provider = embedding_cost.provider
    model = embedding_cost.model
    cost = format_cost(embedding_cost.cost_usd, provider, model)
    return f"embeddings `{provider}/{model}` {cost}"


def format_cost(cost_usd: float | None, provider: str, model: str) -> str:
    """Return a run's cost in words: "cost $0.0084", "cost n/a (free provider)" or "cost unknown"."""
    if cost_usd is not None:
        return f"cost ${cost_usd:.4f}"
    # None comes from a free call or from a paid call without token counts. One run uses one
    # provider and model, so they tell the two apart: an Ollama cloud model is paid, a local one
    # is not. The CLI and the PR comment both print these words.
    if is_free_call(provider, model):
        return "cost n/a (free provider)"
    return "cost unknown"
