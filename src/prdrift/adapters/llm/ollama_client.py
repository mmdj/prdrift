"""Ollama adapter: one call to a local or cloud Ollama model."""

import sys
import time

import ollama

from prdrift import config


def chat_json(prompt: str, schema: dict, model: str) -> str:
    """Send one prompt and return the model's JSON answer as text."""
    # The whole prompt goes as a single user message.
    messages = [{"role": "user", "content": prompt}]
    # Wall-clock start of the call.
    started = time.perf_counter()
    # format=schema forces the answer to match the JSON schema.
    # temperature 0 makes the answer as repeatable as possible.
    response = ollama.chat(
        model=model,
        messages=messages,
        format=schema,
        options={"temperature": 0},
    )
    seconds = time.perf_counter() - started
    if config.IS_DEV:
        # stderr keeps the program's normal output (stdout) clean.
        print(
            f"[dev] {model} | {seconds:.2f} s | tokens in {response.prompt_eval_count}"
            f" out {response.eval_count}",
            file=sys.stderr,
        )
    text = response.message.content.strip()
    # Some cloud models ignore format and wrap JSON in ```json ... ``` fences.
    if text.startswith("```"):
        text = text.removeprefix("```json").removeprefix("```")
        text = text.removesuffix("```").strip()
    # Raw JSON text; the caller validates it with Pydantic.
    return text
