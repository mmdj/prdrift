"""Anthropic adapter: the LLMClient port on the official anthropic SDK (Claude models)."""

import time
from typing import Any, Final

import anthropic

from prdrift.adapters.llm.call_log import log_llm_call
from prdrift.application.llm_client import (
    LLMAnswer,
    LLMClient,
    LLMProviderError,
    LLMResponseError,
    LLMTimeoutError,
    parse_retry_after,
)
from prdrift.config import DEFAULT_LLM_TIMEOUT_SECONDS, LLM_CONNECT_TIMEOUT_SECONDS

# Upper limit for one answer, thinking included. 16000 is the SDK's advice for a call without
# streaming: a much larger limit can hit the HTTP timeout. Our JSON answers are far shorter.
MAX_ANSWER_TOKENS = 16_000
# How hard Claude thinks before it answers. Claude Opus 5.5 and 5.6 always think; "medium" is their
# default, pinned here so a new default from Anthropic cannot silently change cost and quality
# between two baseline runs. Thinking tokens are paid as output and count against MAX_ANSWER_TOKENS.
EFFORT: Final = "medium"

# Retries the SDK makes after a failed request; see the comment in AnthropicClient.__init__.
SDK_MAX_RETRIES = 1

# Stop reasons after which the answer must not be used, even if its text parses as JSON.
UNUSABLE_STOP_REASONS = {
    # A cut answer can still be valid JSON (a shorter list), so it must fail loudly.
    "max_tokens": "the answer was cut off at the token limit",
    # The same cut, caused by a prompt so long that the answer no longer fits the context window.
    "model_context_window_exceeded": "the answer was cut off: the context window is full",
    # A refused answer may not follow the schema at all.
    "refusal": "the model refused to answer",
    # New in the 5.6 models: the API itself says that the answer breaks the schema.
    "schema_enforcement_failed": "the answer does not match the JSON schema",
}


def make_anthropic_schema(json_schema: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of the schema reduced to what Anthropic's structured output accepts.

    The API needs "additionalProperties": false on every object and rejects keywords such as
    "default", "pattern" or "minLength". Pydantic writes all of these, so the SDK's own helper
    removes them and moves their text into "description", where the model can still read it.
    Our Pydantic check after the call stays the real gate for patterns and defaults.
    """
    return anthropic.transform_schema(json_schema)


class AnthropicClient(LLMClient):
    """LLMClient that sends one prompt to a Claude model and returns its JSON answer."""

    provider = "anthropic"

    def __init__(
        self, model: str, api_key: str, timeout_seconds: float = DEFAULT_LLM_TIMEOUT_SECONDS
    ) -> None:
        self.model = model
        # The SDK itself retries 408, 409, 429, 5xx and connection errors, so no retry loop here.
        # timeout is per attempt, and the SDK also retries a timed-out request. With its default
        # of 2 retries a dead provider would hold us 3 x timeout_seconds (15 min at 300 s), so we
        # allow one retry: at most about 2 x timeout_seconds plus a short pause in between.
        # A server that does not even accept the connection fails sooner.
        timeout = anthropic.Timeout(
            timeout_seconds, connect=min(LLM_CONNECT_TIMEOUT_SECONDS, timeout_seconds)
        )
        self.sdk_client = anthropic.Anthropic(
            api_key=api_key, timeout=timeout, max_retries=SDK_MAX_RETRIES
        )

    def ask_for_json(self, prompt: str, json_schema: dict[str, Any]) -> LLMAnswer:
        """Send the prompt as one user message; return the answer text with tokens and time."""
        output_format: anthropic.types.JSONOutputFormatParam = {
            "type": "json_schema",
            "schema": make_anthropic_schema(json_schema),
        }
        start_time = time.perf_counter()
        # No temperature, unlike the other adapters: Claude Opus 5.5 and 5.6 always think
        # before they answer and reject sampling settings with HTTP 400.
        try:
            response = self.sdk_client.messages.create(
                model=self.model,
                max_tokens=MAX_ANSWER_TOKENS,
                messages=[{"role": "user", "content": prompt}],
                output_config={"effort": EFFORT, "format": output_format},
            )
        except anthropic.APIStatusError as error:
            # Raised after the SDK's own retry: 429 and 5xx were already tried again once.
            raise LLMProviderError(
                f"{self.provider}/{self.model}: {error.message}",
                error.status_code,
                retry_after_seconds=parse_retry_after(error.response.headers.get("retry-after")),
            ) from error
        except anthropic.APITimeoutError as error:
            # Before APIConnectionError: a timeout is a kind of connection error in the SDK.
            waited_seconds = time.perf_counter() - start_time
            raise LLMTimeoutError(self.provider, self.model, waited_seconds) from error
        except anthropic.APIConnectionError as error:
            # No answer at all: no network.
            raise LLMProviderError(f"{self.provider}: {error.message}", status_code=None) from error
        duration_ms = round((time.perf_counter() - start_time) * 1000)
        # The text block, not the first block: the answer starts with a thinking block.
        # No text block at all gives "", which then fails validation with a clear error.
        answer_text = next((block.text for block in response.content if block.type == "text"), "")
        answer = LLMAnswer(
            text=answer_text,
            provider=self.provider,
            model=self.model,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            duration_ms=duration_ms,
            stop_reason=response.stop_reason,
            model_version=response.model,
            cache_read_input_tokens=response.usage.cache_read_input_tokens,
            cache_write_input_tokens=response.usage.cache_creation_input_tokens,
        )
        log_llm_call(answer)
        if response.stop_reason in UNUSABLE_STOP_REASONS:
            reason = UNUSABLE_STOP_REASONS[response.stop_reason]
            # Only a refusal has details, and even then the category can be missing.
            if response.stop_details is not None and response.stop_details.category is not None:
                reason = f"{reason} (category: {response.stop_details.category})"
            raise LLMResponseError(f"{self.provider}/{self.model}: {reason}", answer)
        return answer
