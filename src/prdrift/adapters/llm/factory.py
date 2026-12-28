"""Build the LLM client for a provider name: the one place that knows URLs, keys and default models.

DEFAULT_MODELS is the only list of provider names. config.py does not repeat it: config is imported
by the application layer, so it must not import adapters, while this adapter module may import
config. Entry points get the allowed names from here (--provider choices) and from the error below.
"""

import os

from prdrift import config
from prdrift.adapters.llm.anthropic_client import AnthropicClient
from prdrift.adapters.llm.ollama_client import OllamaClient
from prdrift.adapters.llm.openai_compat import OpenAICompatibleClient
from prdrift.application.llm_client import LLMClient

# Default model per provider; --model or the model argument overrides it.
# Other models we measured: "gpt-oss:20b-cloud" (reasons first: slower, more tokens),
# "granite4.2:8b" and "granite4.2:3b" (local CPU: very slow, weaker).
DEFAULT_MODELS = {
    "ollama": "gemma4:cloud",  # won the early model comparison
    "ollama-openai": "gemma4:cloud",  # the same model through the OpenAI-compatible API
    "groq": "openai/gpt-oss-20b",  # supports json_schema on Groq
    # Cloudflare Workers AI, cost baseline 2026-11-20 (check_pr/v2, 24 checks): gpt-oss-120b 19/24,
    # median 9.8 s; "@cf/meta/llama-3.3-70b-instruct-fp8-fast" 13/24 (faster, 6.6 s, but it missed
    # contradictions and reported behaviour that was not in the code). Both found 7 of 7
    # requirements in extraction. "@cf/google/gemma-4-26b-a4b-it" gave no answer with a schema.
    "cloudflare": "@cf/openai/gpt-oss-120b",
    # Eval run of 2026-12-28: 49 of 51 statuses right, median $0.0175 per PR. Anthropic keeps the
    # requests of this model for 30 days; "claude-opus-5-5" costs the same and has no such rule.
    # Other priced models (domain/cost.py): "claude-sonnet-5-5", "claude-haiku-4-5".
    "anthropic": "claude-opus-5-6",
}

OLLAMA_OPENAI_BASE_URL = "http://localhost:11434/v1"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_API_KEY_VARIABLE = "GROQ_API_KEY"
# Groq's free tier allows 8,000 tokens per minute for openai/gpt-oss-20b (console.groq.com/docs/
# rate-limits, checked 2026-11-20). Measured on 2026-11-20 with the default 16,000: the first check
# of a minute passed, the next one was refused with 413 "Request too large" (Groq counted 13,662
# tokens for it). With 6,000 the cost baseline ran all six cases without a 413. Extraction answers
# on Groq used 2,486-2,748 tokens, so 6,000 leaves room.
GROQ_MAX_ANSWER_TOKENS = 6_000
ANTHROPIC_API_KEY_VARIABLE = "ANTHROPIC_API_KEY"
# Workers AI needs the account id in the URL and an API token with the "Workers AI" permission.
CLOUDFLARE_BASE_URL_TEMPLATE = "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1"
# PRDrift's own names, set in .env, not the common CLOUDFLARE_API_TOKEN: a variable that also lives
# in the Windows user environment (other tools on this machine use it) wins over .env under
# "uv run --env-file", so PRDrift would quietly run with another tool's token.
CLOUDFLARE_API_TOKEN_VARIABLE = "PRDRIFT_CLOUDFLARE_API_TOKEN"
CLOUDFLARE_ACCOUNT_ID_VARIABLE = "PRDRIFT_CLOUDFLARE_ACCOUNT_ID"
# Providers that need settings from the environment; the others run without any. A tuple, because
# Cloudflare needs two.
API_KEY_VARIABLES: dict[str, tuple[str, ...]] = {
    "groq": (GROQ_API_KEY_VARIABLE,),
    "anthropic": (ANTHROPIC_API_KEY_VARIABLE,),
    "cloudflare": (CLOUDFLARE_API_TOKEN_VARIABLE, CLOUDFLARE_ACCOUNT_ID_VARIABLE),
}


def read_api_key(variable_name: str) -> str:
    """Return the API key from the environment; fail fast with a hint when it is not set."""
    api_key = os.environ.get(variable_name)
    if not api_key:
        raise ValueError(
            f"{variable_name} is not set: add it to .env and run with 'uv run --env-file .env ...'"
        )
    return api_key


def list_ready_providers() -> list[str]:
    """Return the providers that can be used now: no key needed, or their key is set.

    A local Ollama that is not running still counts: only a real call can find that out.
    """
    return [
        provider
        for provider in DEFAULT_MODELS
        if all(os.environ.get(variable) for variable in API_KEY_VARIABLES.get(provider, ()))
    ]


def make_llm_client(provider: str, model: str | None = None) -> LLMClient:
    """Return a ready client for the provider; fail fast on a bad provider, key or timeout."""
    if provider not in DEFAULT_MODELS:
        allowed_providers = ", ".join(DEFAULT_MODELS)
        # The name comes from --provider or from PRDRIFT_LLM_PROVIDER; say both, so a typo left
        # in the shell is easy to find.
        raise ValueError(
            f"Unknown LLM provider {provider!r} (from --provider or PRDRIFT_LLM_PROVIDER); "
            f"allowed: {allowed_providers}"
        )
    chosen_model = model or DEFAULT_MODELS[provider]
    # Checked here, before the first LLM call, so a typo stops the run before any work.
    timeout_seconds = config.read_llm_timeout_seconds()

    if provider == "ollama":
        return OllamaClient(chosen_model, timeout_seconds)
    if provider == "ollama-openai":
        # Ollama ignores the key, but the openai SDK refuses to start without one.
        return OpenAICompatibleClient(
            provider,
            chosen_model,
            OLLAMA_OPENAI_BASE_URL,
            api_key="ollama",
            timeout_seconds=timeout_seconds,
            # Ollama's OpenAI endpoint does not know "max_completion_tokens".
            answer_limit_field="max_tokens",
        )
    # Paid and cloud providers: check the key now, before any work, not at the first request.
    if provider == "groq":
        api_key = read_api_key(GROQ_API_KEY_VARIABLE)
        return OpenAICompatibleClient(
            provider,
            chosen_model,
            GROQ_BASE_URL,
            api_key,
            timeout_seconds=timeout_seconds,
            max_answer_tokens=GROQ_MAX_ANSWER_TOKENS,
        )
    if provider == "cloudflare":
        api_token = read_api_key(CLOUDFLARE_API_TOKEN_VARIABLE)
        account_id = read_api_key(CLOUDFLARE_ACCOUNT_ID_VARIABLE)
        # The URL holds the account id: it goes only to the SDK, never into a log line or an error
        # (the adapter's messages name the provider and the model, not the URL).
        base_url = CLOUDFLARE_BASE_URL_TEMPLATE.format(account_id=account_id)
        # Workers AI accepts "max_completion_tokens" (checked 2026-11-20), the adapter's default.
        return OpenAICompatibleClient(
            provider, chosen_model, base_url, api_token, timeout_seconds=timeout_seconds
        )
    # provider == "anthropic"
    api_key = read_api_key(ANTHROPIC_API_KEY_VARIABLE)
    return AnthropicClient(chosen_model, api_key, timeout_seconds)
