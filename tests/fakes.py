"""Test doubles shared by several test files."""

from typing import Any

from prdrift.application.llm_client import LLMAnswer


class FakeLLMClient:
    """Stands in for a real LLMClient: returns a fixed JSON text, counts calls, keeps the prompts.

    The default provider is a free one ("ollama"), so the accounting wrapper needs no price for it.
    Pass error to make every call raise that exception instead of answering.
    """

    def __init__(
        self,
        answer_text: str,
        provider: str = "ollama",
        model: str = "fake-model",
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        error: Exception | None = None,
    ) -> None:
        self.answer_text = answer_text
        self.provider = provider
        self.model = model
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.error = error
        self.call_count = 0
        self.prompts: list[str] = []

    def ask_for_json(self, prompt: str, json_schema: dict[str, Any]) -> LLMAnswer:
        """Record the call and return the fixed answer, or raise the given error."""
        self.call_count += 1
        self.prompts.append(prompt)
        if self.error is not None:
            raise self.error
        return LLMAnswer(
            text=self.answer_text,
            provider=self.provider,
            model=self.model,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            duration_ms=0,
            stop_reason="stop",
        )
