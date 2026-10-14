"""The LLM client the application talks to: its interface, its answer and its two errors.

No SDK here. The application depends only on this file; adapters in prdrift.adapters.llm implement
LLMClient for each provider. In ARCHITECTURE §4 terms this is a "port": the application's own
description of something it needs from the outside world. Every other port gets its own file.
"""

from abc import abstractmethod
from typing import Any, Protocol

from pydantic import BaseModel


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
    # Why the model stopped, in the provider's own words: a normal end is "stop" (Ollama, OpenAI
    # API) or "end_turn" (Anthropic); a cut answer is "length" or "max_tokens".
    # None when the provider does not say.
    stop_reason: str | None
    # The model name the provider reported in its answer. It can be more exact than the requested
    # model name, and it is a fact we cannot get back later (ADR-0003 §7.1 "model_version").
    model_version: str | None = None
    # Input tokens read from or written to the provider's prompt cache; None when the provider
    # does not report them. Anthropic counts them outside input_tokens, OpenAI-compatible APIs
    # count cache reads inside it. Always 0 today: no request asks for caching yet (week 6).
    cache_read_input_tokens: int | None = None
    cache_write_input_tokens: int | None = None


class LLMResponseError(Exception):
    """The model's answer cannot be used at all, for example because it was cut off at the token limit."""

    def __init__(self, message: str, answer: LLMAnswer | None = None) -> None:
        super().__init__(message)
        # The unusable answer, when one came back. The tokens of a cut answer are paid too,
        # so the accounting wrapper takes them from here for the ledger.
        self.answer = answer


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


class LLMClient(Protocol):
    """Any language model that answers one prompt with JSON text.

    The client only returns the text; the caller validates it. Providers follow a JSON schema with
    different strictness, so the caller's Pydantic check is the one check every provider passes through.

    A Protocol checks the shape, not the family tree: any class with these attributes and this
    method fits. Adapters still name it (class OllamaClient(LLMClient)), so a reader sees the
    contract and a type checker verifies it at the class; test fakes match it by shape only.
    """

    provider: str
    model: str

    # abstractmethod: an adapter that names this interface but forgets the method cannot even be
    # created (TypeError). Without it, it would silently inherit the "..." body and return None.
    @abstractmethod
    def ask_for_json(self, prompt: str, json_schema: dict[str, Any]) -> LLMAnswer:
        """Send one prompt and return the answer; raise LLMResponseError if the answer was cut off."""
        ...
