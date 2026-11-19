import pytest

from prdrift import config
from prdrift.adapters.llm.anthropic_client import AnthropicClient
from prdrift.adapters.llm.factory import (
    ANTHROPIC_API_KEY_VARIABLE,
    DEFAULT_MODELS,
    GROQ_API_KEY_VARIABLE,
    OLLAMA_OPENAI_BASE_URL,
    list_ready_providers,
    make_llm_client,
)
from prdrift.adapters.llm.ollama_client import OllamaClient
from prdrift.adapters.llm.openai_compat import OpenAICompatibleClient
from prdrift.domain.cost import PRICES_USD_PER_MILLION_TOKENS


def test_unknown_provider_raises_with_allowed_list():
    with pytest.raises(
        ValueError, match="PRDRIFT_LLM_PROVIDER.*allowed: ollama, ollama-openai, groq, anthropic"
    ):
        make_llm_client("openia")


def test_groq_without_key_raises_naming_the_variable(monkeypatch):
    monkeypatch.delenv(GROQ_API_KEY_VARIABLE, raising=False)

    with pytest.raises(ValueError, match=GROQ_API_KEY_VARIABLE):
        make_llm_client("groq")


def test_groq_with_key_uses_the_default_model(monkeypatch):
    monkeypatch.setenv(GROQ_API_KEY_VARIABLE, "test-key")

    client = make_llm_client("groq")

    assert isinstance(client, OpenAICompatibleClient)
    assert client.model == DEFAULT_MODELS["groq"]
    assert client.answer_limit_field == "max_completion_tokens"


def test_ollama_openai_uses_the_local_base_url():
    client = make_llm_client("ollama-openai")

    assert isinstance(client, OpenAICompatibleClient)
    assert client.provider == "ollama-openai"
    assert client.base_url == OLLAMA_OPENAI_BASE_URL
    # Ollama's OpenAI endpoint does not accept "max_completion_tokens".
    assert client.answer_limit_field == "max_tokens"


def test_ollama_with_explicit_model():
    client = make_llm_client("ollama", "granite4.2:8b")

    assert isinstance(client, OllamaClient)
    assert client.model == "granite4.2:8b"


def test_anthropic_without_key_raises_naming_the_variable(monkeypatch):
    monkeypatch.delenv(ANTHROPIC_API_KEY_VARIABLE, raising=False)

    with pytest.raises(ValueError, match=ANTHROPIC_API_KEY_VARIABLE):
        make_llm_client("anthropic")


def test_anthropic_with_key_uses_the_default_model(monkeypatch):
    monkeypatch.setenv(ANTHROPIC_API_KEY_VARIABLE, "test-key")

    client = make_llm_client("anthropic")

    assert isinstance(client, AnthropicClient)
    assert client.model == "claude-opus-5-5"


def test_default_anthropic_model_has_a_price():
    assert ("anthropic", DEFAULT_MODELS["anthropic"]) in PRICES_USD_PER_MILLION_TOKENS


def test_every_client_gets_the_timeout_from_the_environment(monkeypatch):
    monkeypatch.setattr(config, "LLM_TIMEOUT_SECONDS_TEXT", "30")
    monkeypatch.setenv(GROQ_API_KEY_VARIABLE, "test-key")
    monkeypatch.setenv(ANTHROPIC_API_KEY_VARIABLE, "test-key")

    ollama_client = make_llm_client("ollama")
    groq_client = make_llm_client("groq")
    anthropic_client = make_llm_client("anthropic")

    # The answer may take up to 30 s; opening the connection only LLM_CONNECT_TIMEOUT_SECONDS.
    ollama_timeout = ollama_client.sdk_client._client.timeout
    for timeout in (
        ollama_timeout,
        groq_client.sdk_client.timeout,
        anthropic_client.sdk_client.timeout,
    ):
        assert timeout.read == 30
        assert timeout.connect == config.LLM_CONNECT_TIMEOUT_SECONDS


def test_bad_timeout_stops_before_any_client_is_built(monkeypatch):
    monkeypatch.setattr(config, "LLM_TIMEOUT_SECONDS_TEXT", "two minutes")

    with pytest.raises(ValueError, match="PRDRIFT_LLM_TIMEOUT_SECONDS"):
        make_llm_client("ollama")


def test_ready_providers_are_the_keyless_ones_plus_those_with_a_key(monkeypatch):
    monkeypatch.delenv(GROQ_API_KEY_VARIABLE, raising=False)
    monkeypatch.setenv(ANTHROPIC_API_KEY_VARIABLE, "test-key")

    assert list_ready_providers() == ["ollama", "ollama-openai", "anthropic"]
