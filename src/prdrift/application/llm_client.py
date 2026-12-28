"""The LLM client the application talks to: its interface, its answer and its errors.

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
    # count cache reads inside it. Always 0 today: no request asks for caching yet.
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

    def __init__(
        self, message: str, status_code: int | None, retry_after_seconds: float | None = None
    ) -> None:
        super().__init__(message)
        # HTTP status from the provider; None when there was no answer at all (server unreachable).
        self.status_code = status_code
        # How long the provider asked us to wait (its "retry-after" header, mostly with a 429);
        # None when it did not say.
        self.retry_after_seconds = retry_after_seconds

    @property
    def is_temporary(self) -> bool:
        """True for 429 and 5xx: trying again later can help. 400, 401, 404 need a fix instead."""
        if self.status_code is None:
            return False
        return self.status_code == 429 or self.status_code >= 500


class LLMTimeoutError(LLMProviderError):
    """The provider did not answer within our time limit (PRDRIFT_LLM_TIMEOUT_SECONDS).

    A subclass, not a flag on LLMProviderError: every caller that already handles LLMProviderError
    keeps working unchanged, and a caller that wants a better message (the CLI) can catch this one.
    It is temporary: a slow or overloaded provider often answers again a few minutes later.
    """

    def __init__(self, provider: str, model: str, waited_seconds: float) -> None:
        self.provider = provider
        self.model = model
        # Measured on our side, SDK retries included, so it can be longer than the time limit.
        self.waited_seconds = waited_seconds
        super().__init__(f"{self.describe_wait()} or pick another provider", status_code=None)

    def describe_wait(self) -> str:
        """Return what happened and the first advice; the one place this text is written.

        The CLI adds its own ending (the providers ready to switch to), so the message itself
        ends with a general "or pick another provider".
        """
        return (
            f"{self.provider}/{self.model} did not answer in {self.waited_seconds:.0f} s; "
            "the provider may be overloaded, try again later"
        )

    @property
    def is_temporary(self) -> bool:
        """Always True: trying again later, or with another provider, can help."""
        return True


def describe_llm_failure(error: Exception) -> str:
    """Return why an LLM call failed in our own words, safe to show in a PR comment or an API answer.

    The error's own text is never used: a provider may name the account in it (a Groq rate limit
    message holds the organization id).
    """
    if isinstance(error, LLMTimeoutError):
        return "the LLM provider did not answer in time"
    if not isinstance(error, LLMProviderError):
        # A cut answer or an answer that breaks the schema.
        return "the LLM's answer could not be used"
    if error.status_code is None:
        return "the LLM provider could not be reached"
    if error.status_code == 429:
        reason = "a rate limit or a quota of the LLM provider is reached"
    elif error.status_code >= 500:
        reason = "the LLM provider is busy or down"
    elif error.status_code in (401, 403):
        reason = "the LLM provider refused the server's login"
    else:
        reason = "the LLM provider refused the request"
    return f"{reason} (HTTP {error.status_code})"


def parse_retry_after(header_value: str | None) -> float | None:
    """Return the seconds from a "retry-after" header, or None when it is missing or not a number.

    The header may also hold a date instead of seconds; providers we use send seconds, so a date
    is treated as "not said".
    """
    if header_value is None:
        return None
    try:
        return float(header_value)
    except ValueError:
        return None


class LLMClient(Protocol):
    """Any language model that answers one prompt with JSON text.

    The client only returns the text; the caller validates it. Providers follow a JSON schema with
    different strictness, so the caller's Pydantic check is the one check every provider passes through.

    A Protocol checks the shape, not the family tree: any class with these attributes and this
    method fits. Adapters still name it (class OllamaClient(LLMClient)), so a reader sees the
    contract and a type checker verifies it at the class; test fakes name it the same way.
    """

    provider: str
    model: str

    # abstractmethod: an adapter that names this interface but forgets the method cannot even be
    # created (TypeError). Without it, it would silently inherit the "..." body and return None.
    @abstractmethod
    def ask_for_json(self, prompt: str, json_schema: dict[str, Any]) -> LLMAnswer:
        """Send one prompt and return the answer; raise LLMResponseError if the answer was cut off."""
        ...
