"""The live check of the page: the visitor's texts go through the same check_pr() as a real PR.

The only module of the page that calls the product's check. The texts are data: nothing here runs,
imports or saves them, and no log line holds them.
"""

import logging
import os

from pydantic import ValidationError

from demo.limits import (
    MAX_DIFF_CHARACTERS,
    MAX_REQUIREMENT_COUNT,
    MAX_REQUIREMENTS_CHARACTERS,
    DailyLimits,
)
from demo.saved_examples import AnswerStatus, ModelAnswer
from prdrift import config
from prdrift.adapters.llm.anthropic_client import AnthropicClient
from prdrift.adapters.llm.factory import (
    ANTHROPIC_API_KEY_VARIABLE,
    read_api_key,
)
from prdrift.application.accounting import (
    LEDGER_FILE_NAME,
    JsonLinesLedger,
    Ledger,
    LedgerEntry,
)
from prdrift.application.check_pr import check_pr
from prdrift.application.llm_client import (
    LLMClient,
    LLMProviderError,
    LLMResponseError,
    LLMTimeoutError,
    describe_llm_failure,
)
from prdrift.domain.models import CheckResult, ExtractedRequirement, Requirement
from prdrift.domain.requirements import assign_requirement_ids

logger = logging.getLogger(__name__)

# The best value for money in our evals (2026-12-29).
LIVE_MODEL = "claude-haiku-5-5"
# A visitor does not wait five minutes, the product's own limit.
TIMEOUT_SECONDS = 60.0


class LiveCheckError(Exception):
    """The live check gave no answer; the message is written for the visitor."""


def is_live_check_ready() -> bool:
    """Say whether the server has the key of the live model."""
    return bool(os.environ.get(ANTHROPIC_API_KEY_VARIABLE))


def make_live_client() -> LLMClient:
    """Return the client of the live model, with a shorter wait than in the product."""
    return AnthropicClient(LIVE_MODEL, read_api_key(ANTHROPIC_API_KEY_VARIABLE), TIMEOUT_SECONDS)


def make_live_ledger() -> Ledger:
    """Return the ledger every model call is written to; it never holds the texts."""
    return JsonLinesLedger(config.DATA_DIR / LEDGER_FILE_NAME)


def split_requirements(requirements_text: str) -> list[str]:
    """Return one requirement per line, without empty lines and list marks."""
    # "- " with the space: "-5 degrees" starts with a minus, not with a list mark.
    lines = (line.strip().removeprefix("- ").strip() for line in requirements_text.splitlines())
    # A line of dashes only is an empty list item or a ruler.
    return [line for line in lines if line.strip("-")]


def find_text_problem(requirements_text: str, diff: str) -> str | None:
    """Return why the texts cannot be checked, or None. Runs on the server, before any call."""
    requirement_count = len(split_requirements(requirements_text))
    if requirement_count == 0:
        return "Write at least one requirement."
    if not diff.strip():
        return "The pull request is empty."
    if len(requirements_text) > MAX_REQUIREMENTS_CHARACTERS:
        return f"The requirements are longer than {MAX_REQUIREMENTS_CHARACTERS:,} characters."
    if requirement_count > MAX_REQUIREMENT_COUNT:
        return f"There are more than {MAX_REQUIREMENT_COUNT} requirements."
    if len(diff) > MAX_DIFF_CHARACTERS:
        return f"The pull request is longer than {MAX_DIFF_CHARACTERS:,} characters."
    return None


def make_requirements(requirements_text: str) -> list[Requirement]:
    """Return the visitor's lines as requirements; each line is its own quote."""
    return assign_requirement_ids(
        [
            ExtractedRequirement(text=line, quote=line, category="functional")
            for line in split_requirements(requirements_text)
        ]
    )


def make_model_answer(check_result: CheckResult, entry: LedgerEntry) -> ModelAnswer:
    """Return what the page shows about one checked answer."""
    return ModelAnswer(
        model=entry.model,
        answered_at=entry.timestamp,
        prompt_version=entry.prompt_version,
        prompt_hash=entry.input_hash,
        statuses=tuple(
            AnswerStatus.model_validate(status.model_dump()) for status in check_result.statuses
        ),
        undocumented_behaviour=tuple(check_result.undocumented_behaviour),
        cost_usd=entry.cost_usd,
        duration_ms=entry.duration_ms,
    )


def find_price_of_failed_call(error: Exception, entries: list[LedgerEntry]) -> float | None:
    """Return what the failed call cost in US dollars, or None when nobody knows it."""
    if isinstance(error, LLMTimeoutError):
        # The model may have worked on the answer we did not wait for, and that is billed.
        return None
    if isinstance(error, LLMProviderError):
        # The provider refused the call or was not reached.
        return 0
    # An answer that cannot be used is billed like any other; its tokens are in the ledger entry.
    return entries[0].cost_usd if entries else None


def run_live_check(
    requirements_text: str,
    diff: str,
    llm_client: LLMClient,
    ledger: Ledger,
    daily_limits: DailyLimits,
) -> ModelAnswer:
    """Ask the live model and return its answer after the product's own quote check.

    Raise LimitReachedError when the day is used up and LiveCheckError when no answer came.
    """
    reserved_call = daily_limits.reserve_call()
    entries: list[LedgerEntry] = []
    try:
        check_result = check_pr(
            make_requirements(requirements_text),
            diff,
            llm_client,
            run_entries=entries,
            ledger=ledger,
        )
    except (LLMProviderError, LLMResponseError, ValidationError) as error:
        logger.warning("live check failed: %s", type(error).__name__)
        real_price = find_price_of_failed_call(error, entries)
        if real_price is not None:
            daily_limits.set_real_price(reserved_call, real_price)
        raise LiveCheckError(f"No live answer: {describe_llm_failure(error)}.") from error
    [entry] = entries
    if entry.cost_usd is not None:
        daily_limits.set_real_price(reserved_call, entry.cost_usd)
    return make_model_answer(check_result, entry)
