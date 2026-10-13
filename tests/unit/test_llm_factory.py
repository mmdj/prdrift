import pytest

from prdrift import config
from prdrift.adapters.llm.factory import (
    DEFAULT_MODELS,
    GROQ_API_KEY_VARIABLE,
    OLLAMA_OPENAI_BASE_URL,
    make_llm_client,
)
from prdrift.adapters.llm.ollama_client import OllamaClient
from prdrift.adapters.llm.openai_compat import OpenAICompatibleClient


def test_config_and_factory_name_the_same_providers():
    assert set(config.LLM_PROVIDERS) == set(DEFAULT_MODELS)


def test_unknown_provider_raises_with_allowed_list():
    with pytest.raises(ValueError, match="allowed: ollama, ollama-openai, groq"):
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


def test_ollama_openai_uses_the_local_base_url():
    client = make_llm_client("ollama-openai")

    assert isinstance(client, OpenAICompatibleClient)
    assert client.provider == "ollama-openai"
    assert client.base_url == OLLAMA_OPENAI_BASE_URL


def test_ollama_with_explicit_model():
    client = make_llm_client("ollama", "granite4.2:8b")

    assert isinstance(client, OllamaClient)
    assert client.model == "granite4.2:8b"
