import anthropic
import httpx2
import pytest
from anthropic.types import (
    Message,
    RefusalStopDetails,
    TextBlock,
    ThinkingBlock,
    Usage,
)

from prdrift.adapters.llm.anthropic_client import (
    SDK_MAX_RETRIES,
    AnthropicClient,
    make_anthropic_schema,
)
from prdrift.application.llm_client import LLMProviderError, LLMResponseError, LLMTimeoutError
from prdrift.domain.models import CheckResult, ExtractionResult

SCHEMA = {
    "title": "Answer",
    "type": "object",
    "properties": {"items": {"type": "array", "items": {"type": "string"}}},
    "required": ["items"],
}


def make_client() -> AnthropicClient:
    return AnthropicClient("claude-opus-5-5", api_key="test-key")


def use_fake_create(monkeypatch, client, stop_reason: str, text: str, stop_details=None) -> dict:
    """Replace the SDK call with one that answers locally; return the dict that gets the request."""
    sent_request: dict = {}

    def fake_create(**request):
        sent_request.update(request)
        # Built without validation, as the SDK builds real answers: the API may send a stop reason
        # that is newer than the installed SDK.
        return Message.model_construct(
            id="msg_test",
            type="message",
            role="assistant",
            model=request["model"],
            # Thinking comes first, the answer text second, as with Claude Opus 5.5.
            content=[
                ThinkingBlock(type="thinking", thinking="", signature="test"),
                TextBlock(type="text", text=text),
            ],
            stop_reason=stop_reason,
            stop_details=stop_details,
            usage=Usage(
                input_tokens=300,
                output_tokens=80,
                cache_read_input_tokens=0,
                cache_creation_input_tokens=0,
            ),
        )

    monkeypatch.setattr(client.sdk_client.messages, "create", fake_create)
    return sent_request


def test_answer_is_the_text_block_with_tokens_and_stop_reason(monkeypatch):
    client = make_client()
    sent_request = use_fake_create(monkeypatch, client, "end_turn", '{"items": []}')

    answer = client.ask_for_json("prompt", SCHEMA)

    assert answer.text == '{"items": []}'
    assert (answer.provider, answer.model) == ("anthropic", "claude-opus-5-5")
    assert (answer.input_tokens, answer.output_tokens) == (300, 80)
    assert answer.stop_reason == "end_turn"
    assert answer.model_version == "claude-opus-5-5"
    assert (answer.cache_read_input_tokens, answer.cache_write_input_tokens) == (0, 0)
    assert sent_request["max_tokens"] == 16_000
    assert sent_request["output_config"]["effort"] == "medium"
    assert sent_request["output_config"]["format"]["type"] == "json_schema"
    assert "temperature" not in sent_request


def test_schema_sent_to_the_api_forbids_extra_fields_everywhere():
    schema = make_anthropic_schema(ExtractionResult.model_json_schema())

    requirement_schema = schema["$defs"]["ExtractedRequirement"]
    assert schema["additionalProperties"] is False
    assert requirement_schema["additionalProperties"] is False
    assert "default" not in requirement_schema["properties"]["critical"]


def test_keywords_the_api_rejects_move_into_the_description():
    # The extraction schema has no pattern any more (the model returns no ID); the check schema has.
    schema = make_anthropic_schema(CheckResult.model_json_schema())

    req_id_schema = schema["$defs"]["RequirementStatus"]["properties"]["req_id"]
    assert "pattern" not in req_id_schema
    assert "^REQ-" in req_id_schema["description"]


@pytest.mark.parametrize("stop_reason", ["max_tokens", "model_context_window_exceeded"])
def test_cut_answer_raises_and_keeps_the_answer(monkeypatch, stop_reason):
    client = make_client()
    use_fake_create(monkeypatch, client, stop_reason, '{"items": []}')

    with pytest.raises(LLMResponseError, match="cut off") as error_info:
        client.ask_for_json("prompt", SCHEMA)
    assert error_info.value.answer is not None
    assert error_info.value.answer.output_tokens == 80


def test_answer_that_breaks_the_schema_raises_and_keeps_the_answer(monkeypatch):
    client = make_client()
    # Valid JSON on purpose: the stop reason alone must stop the answer.
    use_fake_create(monkeypatch, client, "schema_enforcement_failed", '{"items": []}')

    with pytest.raises(LLMResponseError, match="does not match the JSON schema") as error_info:
        client.ask_for_json("prompt", SCHEMA)
    assert error_info.value.answer is not None
    assert error_info.value.answer.output_tokens == 80


def test_refusal_raises_with_its_category(monkeypatch):
    client = make_client()
    details = RefusalStopDetails(type="refusal", category="cyber")
    use_fake_create(monkeypatch, client, "refusal", "", stop_details=details)

    with pytest.raises(LLMResponseError, match="refused.*cyber"):
        client.ask_for_json("prompt", SCHEMA)


def test_auth_error_becomes_provider_error_that_is_not_temporary(monkeypatch):
    client = make_client()
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")

    def fake_create(**sent_request):
        raise anthropic.AuthenticationError(
            "invalid x-api-key", response=httpx2.Response(401, request=request), body=None
        )

    monkeypatch.setattr(client.sdk_client.messages, "create", fake_create)

    with pytest.raises(LLMProviderError) as error_info:
        client.ask_for_json("prompt", SCHEMA)
    assert error_info.value.status_code == 401
    assert not error_info.value.is_temporary


def test_refusal_without_category_has_no_category_text(monkeypatch):
    client = make_client()
    details = RefusalStopDetails(type="refusal", category=None)
    use_fake_create(monkeypatch, client, "refusal", "", stop_details=details)

    with pytest.raises(LLMResponseError) as error_info:
        client.ask_for_json("prompt", SCHEMA)
    assert str(error_info.value) == "anthropic/claude-opus-5-5: the model refused to answer"


def test_client_gets_the_timeout_and_one_retry():
    client = AnthropicClient("claude-opus-5-5", api_key="test-key", timeout_seconds=7)

    timeout = client.sdk_client.timeout
    assert isinstance(timeout, httpx2.Timeout)
    assert timeout.read == 7
    assert timeout.connect == 7
    assert client.sdk_client.max_retries == SDK_MAX_RETRIES == 1


def test_timeout_becomes_temporary_timeout_error(monkeypatch):
    client = make_client()
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")

    def fake_create(**sent_request):
        raise anthropic.APITimeoutError(request=request)

    monkeypatch.setattr(client.sdk_client.messages, "create", fake_create)

    with pytest.raises(LLMTimeoutError, match="anthropic/claude-opus-5-5 did not answer") as (
        error_info
    ):
        client.ask_for_json("prompt", SCHEMA)
    assert error_info.value.is_temporary
