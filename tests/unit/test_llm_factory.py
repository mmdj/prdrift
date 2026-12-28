import httpx
import httpx2
import pytest

from prdrift import config
from prdrift.adapters.llm.anthropic_client import AnthropicClient
from prdrift.adapters.llm.factory import (
    ANTHROPIC_API_KEY_VARIABLE,
    CLOUDFLARE_ACCOUNT_ID_VARIABLE,
    CLOUDFLARE_API_TOKEN_VARIABLE,
    DEFAULT_MODELS,
    GROQ_API_KEY_VARIABLE,
    GROQ_MAX_ANSWER_TOKENS,
    OLLAMA_OPENAI_BASE_URL,
    list_ready_providers,
    make_llm_client,
)
from prdrift.adapters.llm.ollama_client import OllamaClient
from prdrift.adapters.llm.openai_compat import MAX_ANSWER_TOKENS, OpenAICompatibleClient
from prdrift.domain.cost import PRICES_USD_PER_MILLION_TOKENS, compute_cost_usd


def test_unknown_provider_raises_with_allowed_list():
    with pytest.raises(
        ValueError,
        match="PRDRIFT_LLM_PROVIDER.*allowed: ollama, ollama-openai, groq, cloudflare, anthropic",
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
    assert client.model == "claude-opus-5-6"


def test_default_anthropic_model_has_a_price():
    assert ("anthropic", DEFAULT_MODELS["anthropic"]) in PRICES_USD_PER_MILLION_TOKENS


def test_every_client_gets_the_timeout_from_the_environment(monkeypatch):
    monkeypatch.setattr(config, "LLM_TIMEOUT_SECONDS_TEXT", "30")
    monkeypatch.setenv(GROQ_API_KEY_VARIABLE, "test-key")
    monkeypatch.setenv(ANTHROPIC_API_KEY_VARIABLE, "test-key")

    ollama_client = make_llm_client("ollama")
    groq_client = make_llm_client("groq")
    anthropic_client = make_llm_client("anthropic")
    assert isinstance(ollama_client, OllamaClient)
    assert isinstance(groq_client, OpenAICompatibleClient)
    assert isinstance(anthropic_client, AnthropicClient)

    # The answer may take up to 30 s; opening the connection only LLM_CONNECT_TIMEOUT_SECONDS.
    ollama_timeout = ollama_client.sdk_client._client.timeout
    for timeout in (
        ollama_timeout,
        groq_client.sdk_client.timeout,
        anthropic_client.sdk_client.timeout,
    ):
        # Ollama's SDK uses httpx, the other two SDKs use httpx2.
        assert isinstance(timeout, (httpx.Timeout, httpx2.Timeout))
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


FAKE_ACCOUNT_ID = "0123456789abcdef0123456789abcdef"


def use_cloudflare_settings(monkeypatch, token="test-token", account_id=FAKE_ACCOUNT_ID):
    for variable, value in (
        (CLOUDFLARE_API_TOKEN_VARIABLE, token),
        (CLOUDFLARE_ACCOUNT_ID_VARIABLE, account_id),
    ):
        if value is None:
            monkeypatch.delenv(variable, raising=False)
        else:
            monkeypatch.setenv(variable, value)


def test_cloudflare_builds_with_its_account_url_and_default_model(monkeypatch):
    use_cloudflare_settings(monkeypatch)

    client = make_llm_client("cloudflare")

    assert isinstance(client, OpenAICompatibleClient)
    # 19/24 in the cost baseline against 13/24 for llama-3.3-70b.
    assert client.model == "@cf/openai/gpt-oss-120b"
    assert client.base_url == (
        f"https://api.cloudflare.com/client/v4/accounts/{FAKE_ACCOUNT_ID}/ai/v1"
    )
    assert client.answer_limit_field == "max_completion_tokens"


def test_cloudflare_accepts_another_model(monkeypatch):
    use_cloudflare_settings(monkeypatch)

    model = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"

    assert make_llm_client("cloudflare", model).model == model


@pytest.mark.parametrize("missing", [CLOUDFLARE_API_TOKEN_VARIABLE, CLOUDFLARE_ACCOUNT_ID_VARIABLE])
def test_cloudflare_without_one_setting_names_it(monkeypatch, missing):
    use_cloudflare_settings(monkeypatch)
    monkeypatch.delenv(missing)

    with pytest.raises(ValueError, match=f"{missing} is not set"):
        make_llm_client("cloudflare")


def test_cloudflare_is_ready_only_with_both_settings(monkeypatch):
    use_cloudflare_settings(monkeypatch, account_id=None)
    assert "cloudflare" not in list_ready_providers()

    use_cloudflare_settings(monkeypatch)
    assert "cloudflare" in list_ready_providers()


def test_cloudflare_is_free():
    # The account is on the Workers Free plan: over the daily allowance requests are refused.
    assert (
        compute_cost_usd("cloudflare", "@cf/meta/llama-3.3-70b-instruct-fp8-fast", 900, 400) is None
    )


def test_cloudflare_ignores_the_common_variable_names(monkeypatch):
    # Another tool's token in the Windows user environment must never reach PRDrift.
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "token-of-another-tool")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", FAKE_ACCOUNT_ID)

    assert "cloudflare" not in list_ready_providers()
    with pytest.raises(ValueError, match="PRDRIFT_CLOUDFLARE_API_TOKEN is not set"):
        make_llm_client("cloudflare")


def test_groq_answer_limit_fits_its_free_tier(monkeypatch):
    # 8,000 tokens per minute on the free tier; the reserved answer counts (DRIFT-31).
    monkeypatch.setenv(GROQ_API_KEY_VARIABLE, "test-key")

    client = make_llm_client("groq")

    assert isinstance(client, OpenAICompatibleClient)
    assert client.max_answer_tokens == GROQ_MAX_ANSWER_TOKENS == 6_000


def test_other_openai_compatible_providers_keep_the_large_limit(monkeypatch):
    use_cloudflare_settings(monkeypatch)

    for provider in ("cloudflare", "ollama-openai"):
        client = make_llm_client(provider)
        assert isinstance(client, OpenAICompatibleClient)
        assert client.max_answer_tokens == MAX_ANSWER_TOKENS
