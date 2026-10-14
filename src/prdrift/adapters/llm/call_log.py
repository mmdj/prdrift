"""Diagnostic log line for one LLM call, written the same way by every LLM adapter."""

import logging

from prdrift.application.llm_client import LLMAnswer

logger = logging.getLogger(__name__)


def log_llm_call(answer: LLMAnswer) -> None:
    """Log provider, model, time, tokens and stop reason of one answer at DEBUG level.

    Called before the adapter checks the stop reason, so cut and refused answers are logged too.
    """
    logger.debug(
        "LLM call: provider=%s model=%s time=%.2fs input_tokens=%s output_tokens=%s stop=%s",
        answer.provider,
        answer.model,
        answer.duration_ms / 1000,
        answer.input_tokens,
        answer.output_tokens,
        answer.stop_reason,
    )
