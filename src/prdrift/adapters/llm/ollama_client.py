"""Ollama adapter: send one prompt to a local or cloud Ollama model and get JSON text back."""

import logging
import time
from typing import Any

import ollama

logger = logging.getLogger(__name__)


def strip_code_fence(text: str) -> str:
    """Remove a ```json ... ``` wrapper if the model added one; otherwise return the text as is."""
    text = text.strip()
    if not text.startswith("```"):
        return text
    text = text.removeprefix("```json").removeprefix("```")
    return text.removesuffix("```").strip()


def ask_model_for_json(prompt: str, json_schema: dict[str, Any], model: str) -> str:
    """Send the prompt as one user message and return the model's JSON answer as text.

    The caller must validate the text: this function does not parse it.
    """
    messages = [{"role": "user", "content": prompt}]
    start_time = time.perf_counter()
    # format=json_schema asks the model to answer in this exact JSON shape.
    # temperature 0 makes answers as repeatable as possible (not fully: see week03 notes).
    response = ollama.chat(
        model=model,
        messages=messages,
        format=json_schema,
        options={"temperature": 0},
    )
    elapsed_seconds = time.perf_counter() - start_time
    logger.debug(
        "LLM call: model=%s time=%.2fs input_tokens=%s output_tokens=%s",
        model,
        elapsed_seconds,
        response.prompt_eval_count,
        response.eval_count,
    )
    # content can be None (empty answer); "" then fails validation with a clear error.
    answer_text = response.message.content or ""
    # Some cloud models ignore format and wrap the JSON in a Markdown code fence.
    return strip_code_fence(answer_text)
