"""Ollama adapter: the LLMClient port on the native ollama library (local and Ollama cloud models)."""

import logging
import time
from typing import Any

import ollama

from prdrift.adapters.llm.json_text import strip_code_fence
from prdrift.application.ports import LLMAnswer, LLMProviderError, LLMResponseError

logger = logging.getLogger(__name__)

# Context window in tokens: the prompt (with the whole PRD) and the JSON answer must fit in it
# together. Ollama's own default is only a few thousand tokens, so we set it explicitly. 32768
# leaves room for one long PRD plus its answer; raise it if a document hits the limit.
CONTEXT_WINDOW_TOKENS = 32_768
# Ollama trims a too-long prompt to fit the window without any flag in the answer. The only visible
# sign is a window that is (almost) full, so we treat 95% use as "the input may have been trimmed".
# Known limit: when Ollama reuses a cached start of the prompt it may report fewer input tokens.
FULL_WINDOW_SHARE = 0.95


def is_context_window_full(input_tokens: int | None, output_tokens: int | None) -> bool:
    """True if the call used so much of the context window that Ollama may have trimmed the prompt."""
    used_tokens = (input_tokens or 0) + (output_tokens or 0)
    return used_tokens >= CONTEXT_WINDOW_TOKENS * FULL_WINDOW_SHARE


class OllamaClient:
    """LLMClient that sends one prompt to an Ollama model and returns its JSON answer."""

    provider = "ollama"

    def __init__(self, model: str) -> None:
        self.model = model

    def ask_for_json(self, prompt: str, json_schema: dict[str, Any]) -> LLMAnswer:
        """Send the prompt as one user message; return the answer text with tokens and time."""
        messages = [{"role": "user", "content": prompt}]
        start_time = time.perf_counter()
        # format=json_schema asks the model to answer in this exact JSON shape.
        # temperature 0 makes answers as repeatable as possible (not fully: see week03 notes).
        try:
            response = ollama.chat(
                model=self.model,
                messages=messages,
                format=json_schema,
                options={"temperature": 0, "num_ctx": CONTEXT_WINDOW_TOKENS},
            )
        except ollama.ResponseError as error:
            raise LLMProviderError(
                f"{self.provider}/{self.model}: {error.error}", error.status_code
            ) from error
        except ConnectionError as error:
            # The ollama library raises the built-in ConnectionError when the server is not running.
            raise LLMProviderError(f"{self.provider}: {error}", status_code=None) from error
        duration_ms = round((time.perf_counter() - start_time) * 1000)
        logger.debug(
            "LLM call: provider=%s model=%s time=%.2fs input_tokens=%s output_tokens=%s stop=%s",
            self.provider,
            self.model,
            duration_ms / 1000,
            response.prompt_eval_count,
            response.eval_count,
            response.done_reason,
        )
        # A cut answer can still be valid JSON (a shorter list), so it must fail here, loudly.
        if response.done_reason == "length":
            raise LLMResponseError(
                f"{self.provider}/{self.model}: the answer was cut off at the token limit "
                f"(context window {CONTEXT_WINDOW_TOKENS} tokens)"
            )
        # A trimmed prompt loses its first part (the instructions, the start of the PRD), yet the
        # model still answers with done_reason "stop". Only the token count can reveal it.
        if is_context_window_full(response.prompt_eval_count, response.eval_count):
            raise LLMResponseError(
                f"{self.provider}/{self.model}: the context window is full "
                f"({response.prompt_eval_count} input + {response.eval_count} output tokens of "
                f"{CONTEXT_WINDOW_TOKENS}); the prompt may have been trimmed"
            )
        # content can be None (empty answer); "" then fails validation with a clear error.
        answer_text = response.message.content or ""
        return LLMAnswer(
            # Some cloud models ignore format and wrap the JSON in a Markdown code fence.
            text=strip_code_fence(answer_text),
            provider=self.provider,
            model=self.model,
            input_tokens=response.prompt_eval_count,
            output_tokens=response.eval_count,
            duration_ms=duration_ms,
            stop_reason=response.done_reason,
        )
