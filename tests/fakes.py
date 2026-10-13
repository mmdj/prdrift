"""Test doubles shared by several test files."""

from typing import Any

from prdrift.application.ports import LLMAnswer


class FakeLLMClient:
    """Stands in for a real LLMClient: returns a fixed JSON text, counts calls, keeps the prompts."""

    def __init__(self, answer_text: str, provider: str = "fake", model: str = "fake-model") -> None:
        self.answer_text = answer_text
        self.provider = provider
        self.model = model
        self.call_count = 0
        self.prompts: list[str] = []

    def ask_for_json(self, prompt: str, json_schema: dict[str, Any]) -> LLMAnswer:
        """Record the call and return the fixed answer."""
        self.call_count += 1
        self.prompts.append(prompt)
        return LLMAnswer(
            text=self.answer_text,
            provider=self.provider,
            model=self.model,
            input_tokens=None,
            output_tokens=None,
            duration_ms=0,
            stop_reason="stop",
        )
