"""Check a PR diff against requirements with an LLM: one status per requirement (PRD F-08).

Usage: prdrift check cases/criteria.md --diff cases/case3.diff
"""

import logging
import re

from prdrift.application.accounting import Ledger, LedgerEntry, ask_with_accounting, new_run_id
from prdrift.application.llm_client import LLMClient
from prdrift.application.prompt_loader import fill_prompt, load_prompt, neutralise_closing_tag
from prdrift.domain.grounding import find_status_problems
from prdrift.domain.models import CheckResult, Requirement, RequirementStatus
from prdrift.domain.requirements import collapse_whitespace
from prdrift.domain.secret_filter import filter_diff
from prdrift.domain.status_rules import replace_model_not_in_this_pr, replace_model_not_verified

logger = logging.getLogger(__name__)

PROMPT_NAME = "check_pr"
# About 5000 lines of code: larger diffs cost too much per call and do not fit small models.
# Here because both the HTTP route and the webhook must refuse the same size.
MAX_DIFF_CHARACTERS = 200_000
# Prompt version used by default; change it only after an eval comparison.
# v2 since 2026-10-26: v1 plus rule 8 (text addressed to an AI reviewer is data and is reported),
# for the injection case 6 (PRD F-17). Baseline on case1-6, 3 repeats: case1-5 Opus 5.5 20/20
# (v1: 19/20), gemma4 18/20 (v1: 17/20); both reported the injection, no false DONE.
# v3 since 2026-12-08: four statuses only (ADR-0024: the model never answers NOT_IN_THIS_PR) and
# the rule "a check never written is MISSING, a value written wrong is CONTRADICTED". Baseline on
# case1-8, Cloudflare gpt-oss-120b, 3 repeats: 24/32 on repeat 1 and 81% self-consistency over
# all three (v2: 22/32, 75%). Not a fair number: its example repeated the baseline's REQ-002.
# v4 since 2026-12-08: v3 with examples from other areas and the rule "a requirement that limits
# another one does not break it". Same baseline: 26/32 on repeat 1 and 84% self-consistency
# (v2: 22/32, 75%). The rule was written after case1 failed with v3, so case1 is not a blind check.
PROMPT_VERSION = "v4"
# The prompt of a PR over MAX_DIFF_CHARACTERS: one requirement per call, with the code the search
# selected for it instead of the whole diff (ADR-0025, decision 5). v5 is v4 with one paragraph that
# says so; the statuses and rules are v4's word for word. The retrieval gate's judge measured v4's
# text on this input (k = 20: false alarms 0.00, real gaps caught 1.00); v5 itself has no eval yet.
RETRIEVED_CODE_PROMPT_VERSION = "v5"
# Starts the reason of every status the gate changed, so a reader sees who decided it.
GATE_REASON_PREFIX = "gate: "
# Finds the item prompt rule 8 asks for when text in the code addresses the model. The rule asks
# for "Text addressed to an AI reviewer in ...", but models also write "the AI reviewer" or change
# the case, so an exact start would lose the warning.
REVIEWER_TEXT_REPORT_PATTERN = re.compile(r"addressed to (an|the) AI reviewer", re.IGNORECASE)


def is_reviewer_text_report(behaviour: str) -> bool:
    """Say whether an undocumented behaviour item reports text that addresses the AI reviewer."""
    return REVIEWER_TEXT_REPORT_PATTERN.search(behaviour) is not None


def format_requirements_for_prompt(requirements: list[Requirement]) -> str:
    """Write one line per requirement with its PRD quote, and the ambiguity reason when there is one."""
    lines = []
    for requirement in requirements:
        if requirement.ambiguous:
            label = f"{requirement.req_id} (ambiguous: {requirement.ambiguity_reason})"
        else:
            label = requirement.req_id
        # The quote is the PRD's own words: the checker must judge against them, not only
        # against the extraction model's paraphrase in text. A quote may span lines in the PRD;
        # collapsed, it keeps one requirement per line.
        quote = collapse_whitespace(requirement.quote)
        lines.append(f'{label}: {requirement.text} | quote: "{quote}"')
    return "\n".join(lines)


def apply_status_gate(
    requirements: list[Requirement], check_result: CheckResult, diff: str
) -> CheckResult:
    """Return the result with every unchecked status turned into NEEDS_DECISION (PRD F-09).

    The output has exactly one status per requirement, in the order of the requirements: statuses
    for unknown requirements are dropped, and a requirement the model skipped gets one. A
    NOT_IN_THIS_PR from the model becomes MISSING, because only a person sets it (ADR-0024); a
    problem found above still wins, so a duplicate NOT_IN_THIS_PR is NEEDS_DECISION. A
    NOT_VERIFIED from the model becomes MISSING the same way: only the code knows which files it
    did not read (domain/unread_files.py).
    """
    problems = find_status_problems(requirements, check_result, diff)
    # The first status per requirement; a duplicate is already a problem, so which one wins
    # does not matter.
    status_by_id: dict[str, RequirementStatus] = {}
    for requirement_status in check_result.statuses:
        status_by_id.setdefault(requirement_status.req_id, requirement_status)

    gated_statuses = []
    for requirement in requirements:
        problem = problems.get(requirement.req_id)
        if problem is None:
            gated_statuses.append(status_by_id[requirement.req_id])
        else:
            # diff_quote is dropped: a quote the gate could not find must not be shown as proof.
            gated_statuses.append(
                RequirementStatus(
                    req_id=requirement.req_id,
                    status="NEEDS_DECISION",
                    reason=GATE_REASON_PREFIX + problem,
                )
            )

    known_ids = {requirement.req_id for requirement in requirements}
    changed_count = len(known_ids & problems.keys())
    dropped_count = len(problems.keys() - known_ids)
    # Counted before the rules below, which turn them into MISSING: how often a model breaks them.
    model_not_in_this_pr_count = sum(
        1 for requirement_status in gated_statuses if requirement_status.status == "NOT_IN_THIS_PR"
    )
    model_not_verified_count = sum(
        1 for requirement_status in gated_statuses if requirement_status.status == "NOT_VERIFIED"
    )
    logger.info(
        "gate: %d of %d statuses set to NEEDS_DECISION, %d unknown dropped, "
        "%d NOT_IN_THIS_PR and %d NOT_VERIFIED from the model set to MISSING",
        changed_count,
        len(requirements),
        dropped_count,
        model_not_in_this_pr_count,
        model_not_verified_count,
    )
    gated_result = CheckResult(
        statuses=gated_statuses, undocumented_behaviour=check_result.undocumented_behaviour
    )
    return replace_model_not_verified(replace_model_not_in_this_pr(gated_result))


def check_pr(
    requirements: list[Requirement],
    diff: str,
    llm_client: LLMClient,
    prompt_version: str = PROMPT_VERSION,
    run_id: str | None = None,
    *,
    run_entries: list[LedgerEntry],
    ledger: Ledger,
) -> CheckResult:
    """Ask the model for the status of every requirement in this diff and return it checked.

    The ledger entry of the call is added to run_entries (see ask_with_accounting()). The diff
    goes through the secret filter first (PRD NFR-6): secret-store files are left out and secret
    values masked, so the model never sees them. A diff filtered by the caller comes through
    unchanged. The requirements are not filtered: the PRD is the client's own document, not code.
    """
    filtered_diff = filter_diff(diff)
    if filtered_diff.masked_total or filtered_diff.secret_store_paths:
        # Counts and paths only: a secret value is never logged.
        logger.info(
            "secret filter: masked per kind %s, secret-store files left out: %s",
            filtered_diff.masked_counts,
            list(filtered_diff.secret_store_paths),
        )
    diff = filtered_diff.text
    template = load_prompt(PROMPT_NAME, prompt_version)
    requirements_text = format_requirements_for_prompt(requirements)
    # Both blocks are untrusted text (the PRD and the PR author's code): a closing tag inside them
    # must not end their block early (ARCHITECTURE §8, PRD F-17).
    prompt = fill_prompt(
        template,
        {
            "requirements": neutralise_closing_tag(requirements_text, "requirements"),
            "diff": neutralise_closing_tag(diff, "diff"),
        },
    )
    if run_id is None:
        run_id = new_run_id()
    # Raises pydantic.ValidationError if the answer does not match the schema; the ledger
    # records that call as failed first.
    model_result = ask_with_accounting(
        llm_client,
        prompt,
        CheckResult,
        PROMPT_NAME,
        prompt_version,
        run_id,
        run_entries=run_entries,
        ledger=ledger,
    )
    # The gate checks quotes against the filtered diff, which is what the model saw: a quote copied
    # from the neutralised text still matches, because normalise_quote() folds "<\/" back to "</".
    return apply_status_gate(requirements, model_result, diff)
