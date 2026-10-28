"""HTTP API: the same PR check as `prdrift check`, for a dashboard or another service (PRD M2).

Usage:
    uv run --env-file .env uvicorn prdrift.entrypoints.api.app:app
    then open http://127.0.0.1:8000/docs

Requests carry text only: the requirements and the diff themselves, never a file path or a
repository path. A path in a request would let a caller read any file the server can read (path
traversal), so the server never opens a file named by a request.

There is no authentication yet (PRD F-27, milestone M6): anyone who reaches the port spends the
server's LLM money. Run it on 127.0.0.1 only (uvicorn's default), never with --host 0.0.0.0.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import version

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError, field_validator

from prdrift import config
from prdrift.adapters.llm.factory import DEFAULT_MODELS, list_ready_providers, make_llm_client
from prdrift.application.accounting import LEDGER_FILE_NAME, new_run_id, sum_run_entries
from prdrift.application.check_pr import check_pr
from prdrift.application.llm_client import LLMProviderError, LLMResponseError, LLMTimeoutError
from prdrift.domain.models import (
    REQ_ID_PATTERN,
    ExtractedRequirement,
    Requirement,
    RequirementStatus,
)
from prdrift.domain.requirements import make_quote_key

logger = logging.getLogger(__name__)

PRDRIFT_VERSION = version("prdrift")
# About 5000 lines of code: larger diffs cost too much per call and do not fit small models.
MAX_DIFF_CHARACTERS = 200_000
# Limits on the requirements: everything below goes into a paid prompt, so without them one
# request could make the server pay for a prompt of any size. The largest real PRD so far
# (2026-10-28, data/) has 79 requirements, text up to 267 characters, quote up to 331, ambiguity
# reason up to 79, and 10 635 characters in all; the limits leave about 4-10 times that room.
MAX_REQUIREMENTS = 300
MAX_TEXT_CHARACTERS = 2_000
MAX_QUOTE_CHARACTERS = 2_000
MAX_AMBIGUITY_REASON_CHARACTERS = 1_000
MAX_REQUIREMENTS_CHARACTERS = 100_000
# Real values are "p-0005" and "claude-opus-5-5"; the limits only stop a huge string.
MAX_ANCHOR_ID_CHARACTERS = 50
MAX_MODEL_CHARACTERS = 100
INTERNAL_ERROR_DETAIL = "internal error, see the server log"


class RequirementInput(ExtractedRequirement):
    """One requirement in a request, as `prdrift ingest` stores it, without quote_key.

    The server computes quote_key from the quote itself: a key sent by the caller could point
    to another requirement's identity, so it is ignored (pydantic drops unknown fields).
    """

    # The same fields as ExtractedRequirement, with length limits.
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARACTERS)
    quote: str = Field(min_length=1, max_length=MAX_QUOTE_CHARACTERS)
    ambiguity_reason: str | None = Field(default=None, max_length=MAX_AMBIGUITY_REASON_CHARACTERS)
    req_id: str = Field(pattern=REQ_ID_PATTERN)
    anchor_id: str | None = Field(default=None, max_length=MAX_ANCHOR_ID_CHARACTERS)

    def count_characters(self) -> int:
        """Return how many characters of this requirement go into the prompt."""
        return len(self.text) + len(self.quote) + len(self.ambiguity_reason or "")

    def to_requirement(self) -> Requirement:
        """Return the domain Requirement with the quote_key computed on the server."""
        return Requirement(**self.model_dump(), quote_key=make_quote_key(self.quote))


class CheckRequest(BaseModel):
    """Body of POST /v1/checks: stored requirements and one diff, both as text."""

    # The API does not extract requirements (yet): the caller sends the stored ones.
    requirements: list[RequirementInput] = Field(min_length=1, max_length=MAX_REQUIREMENTS)
    diff: str = Field(min_length=1, max_length=MAX_DIFF_CHARACTERS)
    # None means the server's default: PRDRIFT_LLM_PROVIDER, then the provider's default model.
    provider: str | None = None
    model: str | None = Field(default=None, max_length=MAX_MODEL_CHARACTERS)

    @field_validator("requirements")
    @classmethod
    def check_requirements_size(
        cls, requirements: list[RequirementInput]
    ) -> list[RequirementInput]:
        """Limit the requirements in all: each field below its limit can still add up to a lot."""
        total_characters = sum(requirement.count_characters() for requirement in requirements)
        if total_characters > MAX_REQUIREMENTS_CHARACTERS:
            raise ValueError(
                f"requirements have {total_characters} characters in text, quote and ambiguity "
                f"reason; the limit is {MAX_REQUIREMENTS_CHARACTERS}"
            )
        return requirements

    @field_validator("requirements")
    @classmethod
    def check_req_ids_are_unique(
        cls, requirements: list[RequirementInput]
    ) -> list[RequirementInput]:
        """Reject a repeated req_id: the answer would have two statuses for one id."""
        seen_req_ids = set()
        for requirement in requirements:
            if requirement.req_id in seen_req_ids:
                raise ValueError(f"duplicate req_id {requirement.req_id}")
            seen_req_ids.add(requirement.req_id)
        return requirements

    @field_validator("provider")
    @classmethod
    def check_provider_is_known(cls, provider: str | None) -> str | None:
        """Reject an unknown provider here, so the caller gets 422 with the allowed names."""
        if provider is not None and provider not in DEFAULT_MODELS:
            raise ValueError(
                f"unknown LLM provider {provider!r}; allowed: {', '.join(DEFAULT_MODELS)}"
            )
        return provider


class CheckResponse(BaseModel):
    """Result of one check: the gated statuses and what the run cost."""

    run_id: str
    statuses: list[RequirementStatus]
    undocumented_behaviour: list[str]
    # None when the ledger line of this run was lost (accounting.py logged it); the check
    # itself worked, so the response is still 200.
    input_tokens: int | None
    output_tokens: int | None
    # None for a free provider, or when the ledger line was lost.
    cost_usd: float | None


class ErrorResponse(BaseModel):
    """Body of a failed check; run_id finds the failed call in the ledger and the server log."""

    detail: str
    run_id: str


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Configure logging and check the server's LLM settings once, when the server starts."""
    config.configure_logging()
    # Fail fast (ADR-0012): building the default client checks the provider name, the timeout
    # and the API key, with no network call. A typo in .env stops the server here, instead of
    # turning every request into a 500.
    make_llm_client(config.LLM_PROVIDER)
    yield


app = FastAPI(title="PRDrift", version=PRDRIFT_VERSION, lifespan=lifespan)


@app.get("/health")
def get_health() -> dict[str, str]:
    """Say that the server is up and which PRDrift version it runs."""
    return {"status": "ok", "version": PRDRIFT_VERSION}


def make_error_response(status_code: int, detail: str, run_id: str) -> JSONResponse:
    """Return a JSON error body with the run id, in the shape of ErrorResponse."""
    error = ErrorResponse(detail=detail, run_id=run_id)
    return JSONResponse(status_code=status_code, content=error.model_dump())


# A plain "def", not "async def": check_pr() waits for the LLM with blocking calls, and FastAPI
# runs a plain function in a worker thread, so one slow check does not stop other requests.
@app.post(
    "/v1/checks",
    response_model=CheckResponse,
    responses={
        500: {"model": ErrorResponse},
        502: {"model": ErrorResponse},
        503: {"model": ErrorResponse},
        504: {"model": ErrorResponse},
    },
)
def create_check(request: CheckRequest) -> CheckResponse | JSONResponse:
    """Check one diff against the given requirements and return the statuses and the cost."""
    # A run id of its own, as in the CLI: the ledger can tell what this check cost.
    run_id = new_run_id()
    ledger_path = config.DATA_DIR / LEDGER_FILE_NAME
    provider = request.provider or config.LLM_PROVIDER
    # A provider without its API key is the server's setup, not the caller's mistake and not a
    # bug: 503 says "not available here". The key's variable name stays in the log.
    if provider not in list_ready_providers():
        logger.warning("run %s: provider %s has no API key on this server", run_id, provider)
        return make_error_response(
            503, f"provider {provider} is not configured on this server", run_id
        )
    try:
        requirements = [requirement.to_requirement() for requirement in request.requirements]
        llm_client = make_llm_client(provider, request.model)
        check_result = check_pr(
            requirements, request.diff, llm_client, run_id=run_id, ledger_path=ledger_path
        )
    # LLMTimeoutError first: it is a subclass of LLMProviderError.
    except LLMTimeoutError as error:
        logger.warning("run %s: %s", run_id, error)
        return make_error_response(504, error.describe_wait(), run_id)
    except (LLMResponseError, LLMProviderError) as error:
        logger.warning("run %s: %s: %s", run_id, type(error).__name__, error)
        return make_error_response(502, f"the LLM provider failed: {error}", run_id)
    except ValidationError as error:
        # The model's answer does not match CheckResult: a bad answer from upstream, like
        # LLMResponseError, not a bug of this server. pydantic's text has one line per field.
        logger.warning("run %s: %s", run_id, error)
        return make_error_response(502, f"the model's answer does not match {error.title}", run_id)
    except Exception:
        # The error text may hold a key, a path or client code: only the log gets it.
        logger.exception("run %s: unexpected error", run_id)
        return make_error_response(500, INTERNAL_ERROR_DETAIL, run_id)

    run_totals = sum_run_entries(run_id, ledger_path)
    return CheckResponse(
        run_id=run_id,
        statuses=check_result.statuses,
        undocumented_behaviour=check_result.undocumented_behaviour,
        input_tokens=run_totals.input_tokens if run_totals else None,
        output_tokens=run_totals.output_tokens if run_totals else None,
        cost_usd=run_totals.cost_usd if run_totals else None,
    )
