"""The live calls of the page: the visitor's texts go the same way as those of a real customer.

extract_requirements() reads the PRD, check_pr() the pull request. Only this module calls them for a
visitor. The texts are data: nothing here runs, imports or saves them, and no log line holds them.
"""

import logging
import os
from collections.abc import Callable, Iterable, Sequence

from pydantic import ValidationError

from demo.limits import (
    MAX_DIFF_CHARACTERS,
    MAX_PRD_CHARACTERS,
    MAX_REQUIREMENT_CHARACTERS,
    MAX_REQUIREMENT_COUNT,
    DailyLimits,
)
from demo.saved_examples import AnswerStatus, ModelAnswer
from demo.saved_prds import ExtractedText, Extraction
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
from prdrift.application.extract_requirements import extract_requirements
from prdrift.application.llm_client import (
    LLMClient,
    LLMProviderError,
    LLMResponseError,
    LLMTimeoutError,
    describe_llm_failure,
)
from prdrift.domain.grounding import separate_ungrounded
from prdrift.domain.models import CheckResult, ExtractedRequirement, Requirement
from prdrift.domain.requirements import assign_requirement_ids, collapse_whitespace

logger = logging.getLogger(__name__)

# The best value for money in our evals (2026-12-29).
LIVE_MODEL = "claude-haiku-5-5"
# A visitor does not wait five minutes, the product's own limit.
TIMEOUT_SECONDS = 60.0


class LiveCheckError(Exception):
    """The live check gave no answer; the message is written for the visitor."""


class LiveCheckRefusedError(LiveCheckError):
    """The provider refuses the calls of this page; only the owner of the key can change that."""


def is_live_check_ready() -> bool:
    """Say whether the server has the key of the live model."""
    return bool(os.environ.get(ANTHROPIC_API_KEY_VARIABLE))


def make_live_client() -> LLMClient:
    """Return the client of the live model, with a shorter wait than in the product."""
    return AnthropicClient(LIVE_MODEL, read_api_key(ANTHROPIC_API_KEY_VARIABLE), TIMEOUT_SECONDS)


def make_live_ledger() -> Ledger:
    """Return the ledger every model call is written to; it never holds the texts."""
    return JsonLinesLedger(config.DATA_DIR / LEDGER_FILE_NAME)


def clean_requirements(texts: Iterable[str]) -> tuple[str, ...]:
    """Return the requirements the visitor wrote: each on one line, without the empty fields."""
    lines = (collapse_whitespace(text) for text in texts)
    return tuple(line for line in lines if line)


def find_text_problem(requirements: Sequence[str], diff: str) -> str | None:
    """Return why the texts cannot be checked, or None. Runs on the server, before any call."""
    if not requirements:
        return "Write at least one requirement."
    if not diff.strip():
        return "The pull request is empty."
    if any(len(requirement) > MAX_REQUIREMENT_CHARACTERS for requirement in requirements):
        return f"A requirement is longer than {MAX_REQUIREMENT_CHARACTERS} characters."
    if len(requirements) > MAX_REQUIREMENT_COUNT:
        return f"There are more than {MAX_REQUIREMENT_COUNT} requirements."
    if len(diff) > MAX_DIFF_CHARACTERS:
        return f"The pull request is longer than {MAX_DIFF_CHARACTERS:,} characters."
    return None


def find_prd_problem(prd: str) -> str | None:
    """Return why the PRD cannot be read by the model, or None. Runs before any call."""
    if not prd.strip():
        return "The PRD is empty."
    if len(prd) > MAX_PRD_CHARACTERS:
        return f"The PRD is longer than {MAX_PRD_CHARACTERS:,} characters."
    return None


def make_requirements(texts: Sequence[str]) -> list[Requirement]:
    """Return the visitor's texts as requirements; each text is its own quote."""
    return assign_requirement_ids(
        [ExtractedRequirement(text=text, quote=text, category="functional") for text in texts]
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


def is_refused_by_provider(error: Exception) -> bool:
    """Say whether the provider refused the call for a reason that waiting a minute does not change.

    For example the key is wrong or its monthly spending limit is reached.
    """
    return (
        isinstance(error, LLMProviderError)
        and error.status_code is not None
        and not error.is_temporary
    )


def call_within_limits[AnswerT](
    ask: Callable[[list[LedgerEntry]], AnswerT], daily_limits: DailyLimits
) -> tuple[AnswerT, LedgerEntry]:
    """Run one model call within the limits of the day; return its answer and its ledger entry.

    ask gets the list its entry must be added to. Raise LimitReachedError when the day is used up
    and LiveCheckError when no answer came: LiveCheckRefusedError when the provider refused the call.
    """
    reserved_call = daily_limits.reserve_call()
    entries: list[LedgerEntry] = []
    try:
        answer = ask(entries)
    except (LLMProviderError, LLMResponseError, ValidationError) as error:
        logger.warning(
            "live call failed: %s: %s", type(error).__name__, describe_llm_failure(error)
        )
        real_price = find_price_of_failed_call(error, entries)
        if real_price is not None:
            daily_limits.set_real_price(reserved_call, real_price)
        if is_refused_by_provider(error):
            raise LiveCheckRefusedError("The live check is not available now.") from error
        raise LiveCheckError(f"No live answer: {describe_llm_failure(error)}.") from error
    [entry] = entries
    if entry.cost_usd is not None:
        daily_limits.set_real_price(reserved_call, entry.cost_usd)
    return answer, entry


def run_live_check(
    requirements: Sequence[str],
    diff: str,
    llm_client: LLMClient,
    ledger: Ledger,
    daily_limits: DailyLimits,
) -> ModelAnswer:
    """Ask the live model and return its answer after the product's own quote check."""

    def ask(entries: list[LedgerEntry]) -> CheckResult:
        return check_pr(
            make_requirements(requirements), diff, llm_client, run_entries=entries, ledger=ledger
        )

    check_result, entry = call_within_limits(ask, daily_limits)
    return make_model_answer(check_result, entry)


def run_live_extraction(
    prd: str, llm_client: LLMClient, ledger: Ledger, daily_limits: DailyLimits
) -> Extraction:
    """Ask the live model for the requirements of the PRD; keep those with a real quote."""

    def ask(entries: list[LedgerEntry]) -> list[Requirement]:
        return extract_requirements(prd, llm_client, run_entries=entries, ledger=ledger)

    requirements, entry = call_within_limits(ask, daily_limits)
    grounded, ungrounded = separate_ungrounded(requirements, prd)
    return Extraction(
        model=entry.model,
        answered_at=entry.timestamp,
        prompt_hash=entry.input_hash,
        requirements=tuple(
            ExtractedText(
                text=requirement.text,
                quote=requirement.quote,
                ambiguity_reason=requirement.ambiguity_reason if requirement.ambiguous else None,
            )
            for requirement in grounded
        ),
        ungrounded_count=len(ungrounded),
        cost_usd=entry.cost_usd,
        duration_ms=entry.duration_ms,
    )
