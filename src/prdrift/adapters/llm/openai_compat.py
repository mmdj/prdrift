"""OpenAI-compatible adapter: the LLMClient port for any server that speaks the OpenAI chat API.

One class serves several providers (Ollama's /v1 endpoint, Groq, OpenAI): only base_url, the key and
the model name change.
"""

import json
import re
import time
from typing import Any, Literal, TypedDict

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI, Timeout
from openai.types.chat.completion_create_params import ResponseFormat

from prdrift.adapters.llm.call_log import log_llm_call
from prdrift.adapters.llm.json_text import strip_code_fence
from prdrift.application.llm_client import (
    LLMAnswer,
    LLMClient,
    LLMProviderError,
    LLMResponseError,
    LLMTimeoutError,
    parse_retry_after,
)
from prdrift.config import DEFAULT_LLM_TIMEOUT_SECONDS, LLM_CONNECT_TIMEOUT_SECONDS

# How the JSON schema reaches the model:
# "json_schema" - the provider enforces the schema (only some models support it);
# "json_object" - the provider only promises valid JSON, the schema goes into the prompt text.
SchemaMode = Literal["json_schema", "json_object"]

# Upper limit for one answer, thinking included. Without it a server uses its own default, and
# Groq's is 2048 tokens: gpt-oss is a reasoning model whose thinking counts as output, so a PRD of
# nine requirements already hit the limit (2026-11-19). 16000 is the same value as the Anthropic
# adapter and stays under Groq's maximum for gpt-oss-20b (65,536 output tokens, Groq model docs).
MAX_ANSWER_TOKENS = 16_000
# The request field that carries the limit. Groq and OpenAI use "max_completion_tokens" ("max_tokens"
# is deprecated there); Ollama's OpenAI endpoint accepts only "max_tokens".
AnswerLimitField = Literal["max_completion_tokens", "max_tokens"]


class AnswerLimit(TypedDict, total=False):
    """The answer limit as keyword arguments of the SDK call: exactly one of the two keys."""

    max_completion_tokens: int
    max_tokens: int


# Retries the SDK makes after a failed request; see the comment in OpenAICompatibleClient.__init__.
SDK_MAX_RETRIES = 1

# response_format.json_schema.name must match ^[a-zA-Z0-9_-]{1,64}$, or the API answers HTTP 400.
SCHEMA_NAME_MAX_LENGTH = 64
NOT_ALLOWED_IN_SCHEMA_NAME = re.compile(r"[^a-zA-Z0-9_-]")
# Error code Groq sends with HTTP 400 when the model's JSON breaks the requested schema.
SCHEMA_FAILURE_CODE = "json_validate_failed"
# Text Cloudflare Workers AI answers with when the model could not follow the schema (its JSON mode
# docs); it sends no error code for it.
CLOUDFLARE_SCHEMA_FAILURE_TEXT = "JSON Mode couldn't be met"


def read_error_message(error: APIStatusError) -> str:
    """Return the server's own error text in one line, without the SDK's "Error code: 400 - {...}"."""
    body = error.body
    # The SDK puts the whole answer into error.message ("Error code: 429 - {...}"), which is hard
    # to read in one CLI line. error.body is already unwrapped by the SDK: for Groq and OpenAI,
    # which answer {"error": {"message": ..., "type": ..., "code": ...}}, it holds only the inner
    # {"message": ..., ...}.
    if isinstance(body, dict) and body.get("message"):
        return " ".join(str(body["message"]).split())
    # Cloudflare answers {"errors": [{"message": ..., "code": ...}], "success": false, ...}, which
    # the SDK leaves as it is.
    if isinstance(body, dict) and isinstance(body.get("errors"), list):
        messages = [
            str(item["message"])
            for item in body["errors"]
            if isinstance(item, dict) and "message" in item
        ]
        if messages:
            return " ".join("; ".join(messages).split())
    return " ".join(str(error.message).split())


def make_schema_name(title: str) -> str:
    """Turn a schema title into a name the API accepts: other characters become "_", cut to 64."""
    return NOT_ALLOWED_IN_SCHEMA_NAME.sub("_", title)[:SCHEMA_NAME_MAX_LENGTH]


def can_use_strict_mode(json_schema: Any) -> bool:
    """True if every object in the schema requires all its properties and forbids extra ones.

    Strict mode accepts only such schemas and answers anything else with HTTP 400. Our Pydantic models
    have optional fields with defaults (critical, phase, diff_quote), so today this returns False and
    the provider follows the schema on a best-effort basis; our Pydantic check stays the real gate.
    """
    if isinstance(json_schema, list):
        return all(can_use_strict_mode(item) for item in json_schema)
    if not isinstance(json_schema, dict):
        return True
    if json_schema.get("type") == "object":
        if json_schema.get("additionalProperties") is not False:
            return False
        if set(json_schema.get("required", [])) != set(json_schema.get("properties", {})):
            return False
    # Nested parts ($defs, properties, items) must follow the same rule.
    return all(can_use_strict_mode(value) for value in json_schema.values())


class OpenAICompatibleClient(LLMClient):
    """LLMClient on the openai SDK, pointed at any OpenAI-compatible base_url."""

    def __init__(
        self,
        provider: str,
        model: str,
        base_url: str,
        api_key: str,
        schema_mode: SchemaMode = "json_schema",
        timeout_seconds: float = DEFAULT_LLM_TIMEOUT_SECONDS,
        answer_limit_field: AnswerLimitField = "max_completion_tokens",
        max_answer_tokens: int = MAX_ANSWER_TOKENS,
    ) -> None:
        self.provider = provider
        self.model = model
        self.base_url = base_url
        self.schema_mode = schema_mode
        self.answer_limit_field = answer_limit_field
        # A provider with a small per-minute token budget needs a smaller limit (see factory.py).
        self.max_answer_tokens = max_answer_tokens
        # The SDK itself retries 429 and 5xx answers, so we add no retry loop here.
        # timeout is per attempt, and the SDK also retries a timed-out request. With its default
        # of 2 retries a dead provider would hold us 3 x timeout_seconds (15 min at 300 s), so we
        # allow one retry: at most about 2 x timeout_seconds plus a short pause in between.
        self.sdk_client = OpenAI(
            base_url=base_url,
            api_key=api_key,
            # A server that does not even accept the connection fails sooner.
            timeout=Timeout(
                timeout_seconds, connect=min(LLM_CONNECT_TIMEOUT_SECONDS, timeout_seconds)
            ),
            max_retries=SDK_MAX_RETRIES,
        )

    def build_request(self, prompt: str, json_schema: dict[str, Any]) -> tuple[str, ResponseFormat]:
        """Return the message text and the response_format for the chosen schema mode."""
        if self.schema_mode == "json_object":
            schema_text = json.dumps(json_schema, indent=2)
            instruction = "Answer with one JSON object that matches this JSON schema:"
            message_text = f"{prompt}\n\n{instruction}\n{schema_text}"
            return message_text, {"type": "json_object"}
        response_format: ResponseFormat = {
            "type": "json_schema",
            "json_schema": {
                # Pydantic puts the model name into "title"; "or" also covers an empty title.
                "name": make_schema_name(json_schema.get("title") or "answer"),
                "schema": json_schema,
                "strict": can_use_strict_mode(json_schema),
            },
        }
        return prompt, response_format

    def make_answer_limit(self) -> AnswerLimit:
        """Return the answer limit under the field name this server accepts."""
        if self.answer_limit_field == "max_tokens":
            return {"max_tokens": self.max_answer_tokens}
        else:
            return {"max_completion_tokens": self.max_answer_tokens}

    def ask_for_json(self, prompt: str, json_schema: dict[str, Any]) -> LLMAnswer:
        """Send the prompt as one user message; return the answer text with tokens and time."""
        message_text, response_format = self.build_request(prompt, json_schema)
        # Passed by its name for this server: ** turns the dict into one keyword argument.
        answer_limit = self.make_answer_limit()
        start_time = time.perf_counter()
        try:
            response = self.sdk_client.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": message_text}],
                response_format=response_format,
                # temperature 0 makes answers as repeatable as possible, same as the Ollama adapter.
                temperature=0,
                **answer_limit,
            )
        except APIStatusError as error:
            error_text = read_error_message(error)
            if error.code == SCHEMA_FAILURE_CODE or CLOUDFLARE_SCHEMA_FAILURE_TEXT in error_text:
                # Groq checks the answer against the schema on its own server and returns 400 when
                # the model's JSON breaks it. That is a bad answer, like a ValidationError on our
                # side, not a bad request: callers must record it and go on, not stop. Cloudflare
                # does the same with a text instead of a code.
                raise LLMResponseError(
                    f"{self.provider}/{self.model}: the answer did not match the JSON schema "
                    f"({error.code or error_text})"
                ) from error
            # Raised after the SDK's own retry: 429 and 5xx were already tried again once.
            raise LLMProviderError(
                f"{self.provider}/{self.model}: {error_text}",
                error.status_code,
                retry_after_seconds=parse_retry_after(error.response.headers.get("retry-after")),
            ) from error
        except APITimeoutError as error:
            # Before APIConnectionError: a timeout is a kind of connection error in the SDK.
            waited_seconds = time.perf_counter() - start_time
            raise LLMTimeoutError(self.provider, self.model, waited_seconds) from error
        except APIConnectionError as error:
            # No answer at all: wrong base_url or no network.
            raise LLMProviderError(f"{self.provider}: {error.message}", status_code=None) from error
        duration_ms = round((time.perf_counter() - start_time) * 1000)
        choice = response.choices[0]
        # usage can be missing on some OpenAI-compatible servers.
        usage = response.usage
        input_tokens = usage.prompt_tokens if usage else None
        output_tokens = usage.completion_tokens if usage else None
        # Prompt-cache counts, when the server reports them (OpenAI does; Groq and Ollama may not).
        prompt_details = usage.prompt_tokens_details if usage else None
        # content can be None (empty answer); "" then fails validation with a clear error.
        answer_text = choice.message.content or ""
        answer = LLMAnswer(
            text=strip_code_fence(answer_text),
            provider=self.provider,
            model=self.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            duration_ms=duration_ms,
            stop_reason=choice.finish_reason,
            model_version=response.model,
            cache_read_input_tokens=prompt_details.cached_tokens if prompt_details else None,
            cache_write_input_tokens=prompt_details.cache_write_tokens if prompt_details else None,
        )
        log_llm_call(answer)
        # A cut answer can still be valid JSON (a shorter list), so it must fail here, loudly.
        if choice.finish_reason == "length":
            raise LLMResponseError(
                f"{self.provider}/{self.model}: the answer was cut off at the token limit", answer
            )
        return answer
