"""Ports: what the application needs from the outside world, described without any SDK (ARCHITECTURE §4).

Adapters in prdrift.adapters implement these ports; application code depends only on this file.
"""

from typing import Any, Protocol

from pydantic import BaseModel


class LLMResponseError(Exception):
    """The model's answer cannot be used at all, for example because it was cut off at the token limit."""


class LLMProviderError(Exception):
    """The provider refused or failed the call: an HTTP error status or an unreachable server.

    Adapters raise it instead of their SDK's own errors, so callers never import an SDK.
    """

    def __init__(self, message: str, status_code: int | None) -> None:
        super().__init__(message)
        # HTTP status from the provider; None when there was no answer at all (server unreachable).
        self.status_code = status_code

    @property
    def is_temporary(self) -> bool:
        """True for 429 and 5xx: trying again later can help. 400, 401, 404 need a fix instead."""
        if self.status_code is None:
            return False
        return self.status_code == 429 or self.status_code >= 500


class LLMAnswer(BaseModel):
    """One answer from a language model, with the numbers needed for speed and cost tables."""

    # The answer text. Not validated here: the caller checks it against its Pydantic model.
    text: str
    provider: str
    model: str
    # None when the provider does not report token counts.
    input_tokens: int | None
    output_tokens: int | None
    # Wall-clock time of the call, measured on our side.
    duration_ms: int
    # Why the model stopped: "stop" is a normal end, "length" means the answer was cut off.
    # None when the provider does not say.
    stop_reason: str | None


class LLMClient(Protocol):
    """Any language model that answers one prompt with JSON text.

    The client only returns the text; the caller validates it. Providers follow a JSON schema with
    different strictness, so the caller's Pydantic check is the one check every provider passes through.
    """

    provider: str
    model: str

    def ask_for_json(self, prompt: str, json_schema: dict[str, Any]) -> LLMAnswer:
        """Send one prompt and return the answer; raise LLMResponseError if the answer was cut off."""
        ...
