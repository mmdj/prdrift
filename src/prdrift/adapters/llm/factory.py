"""Build the LLM client for a provider name: the one place that knows URLs, keys and default models."""

import os

from prdrift.adapters.llm.ollama_client import OllamaClient
from prdrift.adapters.llm.openai_compat import OpenAICompatibleClient
from prdrift.application.ports import LLMClient

# Default model per provider; --model or the model argument overrides it.
# Other models we measured: "gpt-oss:20b-cloud" (reasons first: slower, more tokens),
# "granite4.2:8b" and "granite4.2:3b" (local CPU: very slow, weaker).
DEFAULT_MODELS = {
    "ollama": "gemma4:cloud",  # week-2 winner
    "ollama-openai": "gemma4:cloud",  # the same model through the OpenAI-compatible API
    "groq": "openai/gpt-oss-20b",  # supports json_schema on Groq
}

OLLAMA_OPENAI_BASE_URL = "http://localhost:11434/v1"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_API_KEY_VARIABLE = "GROQ_API_KEY"


def make_llm_client(provider: str, model: str | None = None) -> LLMClient:
    """Return a ready client for the provider; fail fast on an unknown provider or a missing key."""
    if provider not in DEFAULT_MODELS:
        allowed_providers = ", ".join(DEFAULT_MODELS)
        raise ValueError(f"Unknown LLM provider {provider!r}; allowed: {allowed_providers}")
    chosen_model = model or DEFAULT_MODELS[provider]

    if provider == "ollama":
        return OllamaClient(chosen_model)
    if provider == "ollama-openai":
        # Ollama ignores the key, but the openai SDK refuses to start without one.
        return OpenAICompatibleClient(
            provider, chosen_model, OLLAMA_OPENAI_BASE_URL, api_key="ollama"
        )

    # provider == "groq". Check the key now, before any work, not at the first request.
    api_key = os.environ.get(GROQ_API_KEY_VARIABLE)
    if not api_key:
        raise ValueError(
            f"{GROQ_API_KEY_VARIABLE} is not set: add it to .env and run with "
            "'uv run --env-file .env ...'"
        )
    return OpenAICompatibleClient(provider, chosen_model, GROQ_BASE_URL, api_key)
