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
    # Other priced models (domain/cost.py): "claude-sonnet-5-5", "claude-haiku-4-5".
    "anthropic": "claude-opus-5-5",
}

OLLAMA_OPENAI_BASE_URL = "http://localhost:11434/v1"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_API_KEY_VARIABLE = "GROQ_API_KEY"
ANTHROPIC_API_KEY_VARIABLE = "ANTHROPIC_API_KEY"
# Providers that need an API key; the others run without one.
API_KEY_VARIABLES = {"groq": GROQ_API_KEY_VARIABLE, "anthropic": ANTHROPIC_API_KEY_VARIABLE}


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
        if provider not in API_KEY_VARIABLES or os.environ.get(API_KEY_VARIABLES[provider])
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
            provider, chosen_model, GROQ_BASE_URL, api_key, timeout_seconds=timeout_seconds
        )
    # provider == "anthropic"
    api_key = read_api_key(ANTHROPIC_API_KEY_VARIABLE)
    return AnthropicClient(chosen_model, api_key, timeout_seconds)
