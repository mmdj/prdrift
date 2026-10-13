"""OpenAI-compatible adapter: the LLMClient port for any server that speaks the OpenAI chat API.

One class serves several providers (Ollama's /v1 endpoint, Groq, OpenAI): only base_url, the key and
the model name change.
"""

import json
import logging
import time
from typing import Any, Literal

from openai import APIConnectionError, APIStatusError, OpenAI

from prdrift.adapters.llm.json_text import strip_code_fence
from prdrift.application.ports import LLMAnswer, LLMProviderError, LLMResponseError

logger = logging.getLogger(__name__)

# How the JSON schema reaches the model:
# "json_schema" - the provider enforces the schema (only some models support it);
# "json_object" - the provider only promises valid JSON, the schema goes into the prompt text.
SchemaMode = Literal["json_schema", "json_object"]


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


class OpenAICompatibleClient:
    """LLMClient on the openai SDK, pointed at any OpenAI-compatible base_url."""

    def __init__(
        self,
        provider: str,
        model: str,
        base_url: str,
        api_key: str,
        schema_mode: SchemaMode = "json_schema",
    ) -> None:
        self.provider = provider
        self.model = model
        self.base_url = base_url
        self.schema_mode = schema_mode
        # The SDK itself retries 429 and 5xx answers twice, so we add no retry loop here.
        self.sdk_client = OpenAI(base_url=base_url, api_key=api_key)

    def build_request(self, prompt: str, json_schema: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """Return the message text and the response_format for the chosen schema mode."""
        if self.schema_mode == "json_object":
            schema_text = json.dumps(json_schema, indent=2)
            instruction = "Answer with one JSON object that matches this JSON schema:"
            message_text = f"{prompt}\n\n{instruction}\n{schema_text}"
            return message_text, {"type": "json_object"}
        response_format = {
            "type": "json_schema",
            "json_schema": {
                # The API wants a short name; Pydantic puts the model name into "title".
                "name": json_schema.get("title", "answer"),
                "schema": json_schema,
                "strict": can_use_strict_mode(json_schema),
            },
        }
        return prompt, response_format

    def ask_for_json(self, prompt: str, json_schema: dict[str, Any]) -> LLMAnswer:
        """Send the prompt as one user message; return the answer text with tokens and time."""
        message_text, response_format = self.build_request(prompt, json_schema)
        start_time = time.perf_counter()
        try:
            response = self.sdk_client.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": message_text}],
                response_format=response_format,
                # temperature 0 makes answers as repeatable as possible, same as the Ollama adapter.
                temperature=0,
            )
        except APIStatusError as error:
            # Raised after the SDK's own retries: 429 and 5xx were already tried again twice.
            raise LLMProviderError(
                f"{self.provider}/{self.model}: {error.message}", error.status_code
            ) from error
        except APIConnectionError as error:
            # No answer at all: wrong base_url, no network, or a timeout after the retries.
            raise LLMProviderError(f"{self.provider}: {error.message}", status_code=None) from error
        duration_ms = round((time.perf_counter() - start_time) * 1000)
        choice = response.choices[0]
        # usage can be missing on some OpenAI-compatible servers.
        input_tokens = response.usage.prompt_tokens if response.usage else None
        output_tokens = response.usage.completion_tokens if response.usage else None
        logger.debug(
            "LLM call: provider=%s model=%s time=%.2fs input_tokens=%s output_tokens=%s stop=%s",
            self.provider,
            self.model,
            duration_ms / 1000,
            input_tokens,
            output_tokens,
            choice.finish_reason,
        )
        # A cut answer can still be valid JSON (a shorter list), so it must fail here, loudly.
        if choice.finish_reason == "length":
            raise LLMResponseError(
                f"{self.provider}/{self.model}: the answer was cut off at the token limit"
            )
        # content can be None (empty answer); "" then fails validation with a clear error.
        answer_text = choice.message.content or ""
        return LLMAnswer(
            text=strip_code_fence(answer_text),
            provider=self.provider,
            model=self.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            duration_ms=duration_ms,
            stop_reason=choice.finish_reason,
        )
