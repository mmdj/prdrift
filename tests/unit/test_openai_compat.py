from typing import Literal

import httpx2
import pytest
from openai import (
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    OpenAI,
    RateLimitError,
)
from openai.types import CompletionUsage
from openai.types.chat import ChatCompletion, ChatCompletionMessage
from openai.types.chat.chat_completion import Choice

from prdrift.adapters.llm.openai_compat import (
    MAX_ANSWER_TOKENS,
    SDK_MAX_RETRIES,
    OpenAICompatibleClient,
    SchemaMode,
    can_use_strict_mode,
    make_schema_name,
)
from prdrift.application.llm_client import LLMProviderError, LLMResponseError, LLMTimeoutError
from prdrift.domain.models import ExtractionResult

# The values the SDK's Choice accepts; the SDK gives them no name of its own.
FinishReason = Literal["stop", "length", "tool_calls", "content_filter", "function_call"]

STRICT_READY_SCHEMA = {
    "title": "Answer",
    "type": "object",
    "properties": {"items": {"type": "array", "items": {"type": "string"}}},
    "required": ["items"],
    "additionalProperties": False,
}


def make_client(schema_mode: SchemaMode = "json_schema") -> OpenAICompatibleClient:
    return OpenAICompatibleClient(
        "ollama-openai", "gemma4:cloud", "http://localhost:11434/v1", "ollama", schema_mode
    )


def use_fake_create(monkeypatch, client, finish_reason: FinishReason, content: str) -> dict:
    """Replace the SDK call with one that answers locally; return the dict that gets the request."""
    sent_request: dict = {}

    def fake_create(**request):
        sent_request.update(request)
        return ChatCompletion(
            id="test",
            created=0,
            model=request["model"],
            object="chat.completion",
            choices=[
                Choice(
                    index=0,
                    finish_reason=finish_reason,
                    message=ChatCompletionMessage(role="assistant", content=content),
                )
            ],
            usage=CompletionUsage(prompt_tokens=200, completion_tokens=40, total_tokens=240),
        )

    monkeypatch.setattr(client.sdk_client.chat.completions, "create", fake_create)
    return sent_request


def test_our_models_are_not_strict_ready():
    # Optional fields with defaults (critical, phase) are not listed in "required".
    assert not can_use_strict_mode(ExtractionResult.model_json_schema())


def test_schema_with_all_fields_required_is_strict_ready():
    assert can_use_strict_mode(STRICT_READY_SCHEMA)


def test_json_schema_mode_sends_the_schema(monkeypatch):
    client = make_client()
    sent_request = use_fake_create(monkeypatch, client, "stop", '```json\n{"items": []}\n```')

    answer = client.ask_for_json("prompt", STRICT_READY_SCHEMA)

    response_format = sent_request["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["name"] == "Answer"
    assert response_format["json_schema"]["strict"] is True
    assert sent_request["temperature"] == 0
    assert answer.text == '{"items": []}'
    assert (answer.input_tokens, answer.output_tokens) == (200, 40)
    assert answer.stop_reason == "stop"
    assert answer.model_version == "gemma4:cloud"
    # This fake usage has no prompt_tokens_details, so the cache counts are unknown.
    assert answer.cache_read_input_tokens is None


def test_json_object_mode_puts_the_schema_into_the_prompt(monkeypatch):
    client = make_client(schema_mode="json_object")
    sent_request = use_fake_create(monkeypatch, client, "stop", '{"items": []}')

    client.ask_for_json("Extract the items.", STRICT_READY_SCHEMA)

    assert sent_request["response_format"] == {"type": "json_object"}
    message_text = sent_request["messages"][0]["content"]
    assert message_text.startswith("Extract the items.")
    assert '"additionalProperties": false' in message_text


def test_cut_off_answer_raises(monkeypatch):
    client = make_client()
    use_fake_create(monkeypatch, client, "length", '{"items": []}')

    with pytest.raises(LLMResponseError, match="cut off") as error_info:
        client.ask_for_json("prompt", STRICT_READY_SCHEMA)
    # The cut answer travels with the error, so the ledger keeps its paid tokens.
    assert error_info.value.answer is not None
    assert error_info.value.answer.output_tokens == 40


def test_auth_error_becomes_provider_error_that_is_not_temporary(monkeypatch):
    client = make_client()
    request = httpx2.Request("POST", "http://localhost:11434/v1/chat/completions")

    def fake_create(**sent_request):
        raise AuthenticationError(
            "invalid key", response=httpx2.Response(401, request=request), body=None
        )

    monkeypatch.setattr(client.sdk_client.chat.completions, "create", fake_create)

    with pytest.raises(LLMProviderError) as error_info:
        client.ask_for_json("prompt", STRICT_READY_SCHEMA)
    assert error_info.value.status_code == 401
    assert not error_info.value.is_temporary


def test_schema_title_with_a_space_becomes_an_allowed_name(monkeypatch):
    client = make_client()
    sent_request = use_fake_create(monkeypatch, client, "stop", '{"items": []}')
    schema_with_space = {**STRICT_READY_SCHEMA, "title": "Extraction Result"}

    client.ask_for_json("prompt", schema_with_space)

    assert sent_request["response_format"]["json_schema"]["name"] == "Extraction_Result"


def test_schema_name_is_cut_to_64_characters():
    assert make_schema_name("A" * 100) == "A" * 64


def test_rate_limit_error_keeps_the_retry_after_seconds(monkeypatch):
    client = make_client()
    request = httpx2.Request("POST", "http://localhost:11434/v1/chat/completions")
    response = httpx2.Response(429, request=request, headers={"retry-after": "7"})

    def fake_create(**sent_request):
        raise RateLimitError("rate limit reached", response=response, body=None)

    monkeypatch.setattr(client.sdk_client.chat.completions, "create", fake_create)

    with pytest.raises(LLMProviderError) as error_info:
        client.ask_for_json("prompt", STRICT_READY_SCHEMA)
    assert error_info.value.is_temporary
    assert error_info.value.retry_after_seconds == 7.0


def test_client_gets_the_timeout_and_one_retry():
    client = OpenAICompatibleClient(
        "groq", "openai/gpt-oss-20b", "https://api.groq.com/openai/v1", "key", timeout_seconds=7
    )

    timeout = client.sdk_client.timeout
    assert isinstance(timeout, httpx2.Timeout)
    assert timeout.read == 7
    # The connect limit is never longer than the whole limit.
    assert timeout.connect == 7
    assert client.sdk_client.max_retries == SDK_MAX_RETRIES == 1


def test_timeout_becomes_temporary_timeout_error(monkeypatch):
    client = make_client()
    request = httpx2.Request("POST", "http://localhost:11434/v1/chat/completions")

    def fake_create(**sent_request):
        raise APITimeoutError(request=request)

    monkeypatch.setattr(client.sdk_client.chat.completions, "create", fake_create)

    with pytest.raises(LLMTimeoutError, match="ollama-openai/gemma4:cloud did not answer") as (
        error_info
    ):
        client.ask_for_json("prompt", STRICT_READY_SCHEMA)
    assert error_info.value.is_temporary
    assert error_info.value.status_code is None


def test_groq_schema_failure_is_a_bad_answer_not_a_setup_error(monkeypatch):
    client = make_client()
    request = httpx2.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    body = {"message": "Failed to validate JSON.", "code": "json_validate_failed"}

    def fake_create(**sent_request):
        raise BadRequestError(
            "Failed to validate JSON.", response=httpx2.Response(400, request=request), body=body
        )

    monkeypatch.setattr(client.sdk_client.chat.completions, "create", fake_create)

    # LLMResponseError, not LLMProviderError(400): the baseline records it and goes on.
    with pytest.raises(LLMResponseError, match="did not match the JSON schema"):
        client.ask_for_json("prompt", STRICT_READY_SCHEMA)


def test_answer_limit_is_sent_as_max_completion_tokens_by_default(monkeypatch):
    # Without a limit Groq stops a reasoning model at 2048 tokens (DRIFT-28).
    client = OpenAICompatibleClient(
        "groq", "openai/gpt-oss-20b", "https://api.groq.com/openai/v1", "key"
    )
    sent_request = use_fake_create(monkeypatch, client, "stop", '{"items": []}')

    client.ask_for_json("prompt", STRICT_READY_SCHEMA)

    assert sent_request["max_completion_tokens"] == MAX_ANSWER_TOKENS
    assert "max_tokens" not in sent_request


def test_answer_limit_can_use_the_older_field_name(monkeypatch):
    # Ollama's OpenAI endpoint knows only "max_tokens".
    client = OpenAICompatibleClient(
        "ollama-openai",
        "gemma4:cloud",
        "http://localhost:11434/v1",
        "ollama",
        answer_limit_field="max_tokens",
    )
    sent_request = use_fake_create(monkeypatch, client, "stop", '{"items": []}')

    client.ask_for_json("prompt", STRICT_READY_SCHEMA)

    assert sent_request["max_tokens"] == MAX_ANSWER_TOKENS
    assert "max_completion_tokens" not in sent_request


CLOUDFLARE_ACCOUNT_ID = "0123456789abcdef0123456789abcdef"
CLOUDFLARE_URL = f"https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/v1"


def make_cloudflare_client_that_fails(monkeypatch, error_class, status, message):
    """Return a Cloudflare client whose call fails with a Workers AI shaped error body."""
    client = OpenAICompatibleClient(
        "cloudflare", "@cf/meta/llama-3.3-70b-instruct-fp8-fast", CLOUDFLARE_URL, "token"
    )
    request = httpx2.Request("POST", f"{CLOUDFLARE_URL}/chat/completions")
    body = {"errors": [{"message": message, "code": 4006}], "success": False, "result": {}}

    def fake_create(**sent_request):
        # The SDK puts the whole body into the message, as it does with the real server.
        raise error_class(
            f"Error code: {status} - {body}",
            response=httpx2.Response(status, request=request),
            body=body,
        )

    monkeypatch.setattr(client.sdk_client.chat.completions, "create", fake_create)
    return client


def test_cloudflare_error_is_one_readable_line_without_the_account_id(monkeypatch):
    client = make_cloudflare_client_that_fails(
        monkeypatch, RateLimitError, 429, "AiError: you have used up your daily free allocation"
    )

    with pytest.raises(LLMProviderError) as error_info:
        client.ask_for_json("prompt", STRICT_READY_SCHEMA)

    message = str(error_info.value)
    assert message == (
        "cloudflare/@cf/meta/llama-3.3-70b-instruct-fp8-fast: "
        "AiError: you have used up your daily free allocation"
    )
    assert CLOUDFLARE_ACCOUNT_ID not in message
    assert error_info.value.is_temporary


def test_cloudflare_schema_failure_is_a_bad_answer_not_a_setup_error(monkeypatch):
    client = make_cloudflare_client_that_fails(
        monkeypatch, BadRequestError, 400, "AiError: JSON Mode couldn't be met"
    )

    with pytest.raises(LLMResponseError, match="did not match the JSON schema.*JSON Mode"):
        client.ask_for_json("prompt", STRICT_READY_SCHEMA)


def test_a_smaller_answer_limit_is_sent_when_given(monkeypatch):
    # Groq's free tier counts the reserved answer against 8,000 tokens per minute (DRIFT-31).
    client = OpenAICompatibleClient(
        "groq",
        "openai/gpt-oss-20b",
        "https://api.groq.com/openai/v1",
        "key",
        max_answer_tokens=6000,
    )
    sent_request = use_fake_create(monkeypatch, client, "stop", '{"items": []}')

    client.ask_for_json("prompt", STRICT_READY_SCHEMA)

    assert sent_request["max_completion_tokens"] == 6000


def test_groq_error_becomes_one_readable_line():
    # A Groq-shaped HTTP answer goes through the real SDK (only the network is replaced), so the
    # test sees the error body exactly as the SDK unwraps it. A hand-built exception once hid that
    # the SDK drops the outer {"error": ...}.
    message = "Rate limit reached for model `openai/gpt-oss-20b` on tokens per minute (TPM)"
    answer = {"error": {"message": message, "type": "tokens", "code": "rate_limit_exceeded"}}

    def answer_with_rate_limit(request):
        return httpx2.Response(429, json=answer)

    client = OpenAICompatibleClient(
        "groq", "openai/gpt-oss-20b", "https://api.groq.com/openai/v1", "key"
    )
    client.sdk_client = OpenAI(
        base_url="https://api.groq.com/openai/v1",
        api_key="key",
        http_client=httpx2.Client(transport=httpx2.MockTransport(answer_with_rate_limit)),
        # No retry: the test needs one answer, not the SDK waiting before a second one.
        max_retries=0,
    )

    with pytest.raises(LLMProviderError) as error_info:
        client.ask_for_json("prompt", STRICT_READY_SCHEMA)
    assert str(error_info.value) == f"groq/openai/gpt-oss-20b: {message}"
    assert "Error code" not in str(error_info.value)
    assert error_info.value.status_code == 429
