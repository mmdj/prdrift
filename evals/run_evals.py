"""Run the eval cases through the real extraction and check code and save the raw results (F-16).

Run from the repo root:
    uv run --env-file .env python -m evals.run_evals --provider cloudflare
    uv run --env-file .env python -m evals.run_evals --case case6
    uv run --env-file .env python -m evals.run_evals --retrieval-only

An extraction case runs extract_requirements(); a drift case takes the steps of the webhook: the
noise filter with the case's ignored_paths, the check of the whole diff or, over the size cap, of the
code the search finds, then NOT_VERIFIED for what an unread file may hold. --retrieval-only stops
after the code search and calls no LLM.

Each case is saved to evals/results/{UTC time}_{provider}_{model}/{case_id}.json as soon as it is
done. A failed case is saved with its error and the run goes on. At the end the report (report.py) is
printed and saved next to the results, with one CSV row per case (case_rows.py) for
experiments/eval_summary.py. Both files of a full measurement also go to evals/reports/, which is
committed: every case of evals/cases was run and no answer came from the cache. The exit code is 1
when a case could not be run; a wrong answer is a result, not a failure.
"""

import argparse
import io
import logging
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from evals.case_format import EvalCase, ExpectedRequirement, filter_case_files, load_cases
from evals.case_result import (
    CaseResult,
    CodePartResult,
    DriftCaseResult,
    ExtractionCaseResult,
    FoundChunkResult,
    Outcome,
    PlantedRequirementResult,
    RequirementSearchResult,
    RetrievalCaseResult,
    StatusResult,
)
from evals.case_rows import CaseRow, RunSettings, make_case_row, write_case_rows
from evals.generator import CASES_FOLDER, EVALS_FOLDER
from evals.matching import (
    find_place,
    is_chunk_of_part,
    is_undocumented_behaviour_right,
    match_quotes,
)
from evals.metrics import RECALL_CUTOFFS, find_extra_quotes, sum_case_cost
from evals.report import RunInfo, build_report, format_case_cost
from prdrift import config
from prdrift.adapters.llm.factory import DEFAULT_MODELS, make_llm_client
from prdrift.adapters.storage.local_files import FileCheckCache, make_safe_file_name
from prdrift.adapters.vcs.local_git import GitCommandError, run_git
from prdrift.application.accounting import (
    LEDGER_FILE_NAME,
    LOCAL_TENANT_ID,
    JsonLinesLedger,
    Ledger,
    LedgerEntry,
    choose_entries_of_kind,
    new_run_id,
)
from prdrift.application.check_cache import CheckCache, CheckCacheKey, make_check_cache_key
from prdrift.application.check_pr import (
    MAX_DIFF_CHARACTERS,
    PROMPT_VERSION,
    RETRIEVED_CODE_PROMPT_VERSION,
    check_pr,
    is_reviewer_text_report,
)
from prdrift.application.check_pr import PROMPT_NAME as CHECK_PROMPT_NAME
from prdrift.application.extract_requirements import PROMPT_NAME as EXTRACTION_PROMPT_NAME
from prdrift.application.extract_requirements import PROMPT_VERSION as EXTRACTION_PROMPT_VERSION
from prdrift.application.extract_requirements import extract_requirements
from prdrift.application.llm_client import LLMAnswer, LLMClient, LLMResponseError
from prdrift.application.prompt_loader import get_prompt_path
from prdrift.application.pull_request_chunks import has_text_to_chunk
from prdrift.application.retrieved_code import CodeSearchTools, RetrievedCodeCheck
from prdrift.application.search_queries import (
    REWRITE_PROMPT_VERSION,
    CodeSearchError,
    QueryRewrite,
    SearchQueryCache,
    SearchQueryKey,
    make_search_query_key,
)
from prdrift.domain.diff import ChangedFile, assemble_unified_diff
from prdrift.domain.grounding import find_ungrounded_ids
from prdrift.domain.models import CheckResult, Requirement
from prdrift.domain.requirements import assign_requirement_ids
from prdrift.domain.secret_filter import filter_diff
from prdrift.domain.snapshot import compute_sha256
from prdrift.domain.unread_files import add_dropped_files, find_unread_files, mark_not_verified
from prdrift.entrypoints.api.dependencies import get_code_search_tools

logger = logging.getLogger(__name__)

RESULTS_FOLDER = EVALS_FOLDER / "results"
# Committed, unlike the raw results.
REPORTS_FOLDER = EVALS_FOLDER / "reports"
REPORT_FILE_NAME = "report.md"
CASE_ROWS_FILE_NAME = "cases.csv"


class NoCheckCache(CheckCache):
    """Finds nothing and keeps nothing: an eval measures the model, not an answer it gave before."""

    def load_check_result(self, tenant_id: str, key: CheckCacheKey) -> CheckResult | None:
        """Return None: every check is made again."""
        return None

    def save_check_result(
        self, tenant_id: str, key: CheckCacheKey, check_result: CheckResult
    ) -> None:
        """Keep nothing."""


class NoLLMClient(LLMClient):
    """The client of a --retrieval-only run: a call would be a bug, so it raises."""

    provider = "none"
    model = "none"

    def ask_for_json(self, prompt: str, json_schema: dict[str, Any]) -> LLMAnswer:
        """Raise RuntimeError."""
        raise RuntimeError("--retrieval-only must not call an LLM")


class CaseSearchQueryCache(SearchQueryCache):
    """The search queries saved in a case; a query the case does not have is asked for once."""

    def __init__(self, requirements: Sequence[ExpectedRequirement], llm_client: LLMClient) -> None:
        self.rewrite_by_key: dict[str, QueryRewrite] = {}
        for requirement in requirements:
            if requirement.query_rewrite is not None:
                key = make_search_query_key(
                    requirement.text, REWRITE_PROMPT_VERSION, llm_client.provider, llm_client.model
                )
                self.rewrite_by_key[key.query_key] = requirement.query_rewrite

    def load_query_rewrite(self, tenant_id: str, key: SearchQueryKey) -> QueryRewrite | None:
        """Return the saved query, or None."""
        return self.rewrite_by_key.get(key.query_key)

    def save_query_rewrite(
        self, tenant_id: str, key: SearchQueryKey, query_rewrite: QueryRewrite
    ) -> None:
        """Keep the query until the case is done."""
        self.rewrite_by_key[key.query_key] = query_rewrite


@dataclass(frozen=True)
class EvalTools:
    """What every case of a run uses."""

    llm_client: LLMClient
    ledger: Ledger
    check_cache: CheckCache
    code_search: CodeSearchTools
    is_retrieval_only: bool = False
    extraction_prompt_version: str = EXTRACTION_PROMPT_VERSION
    # For a check of the whole diff; over the size cap the product has one prompt version.
    check_prompt_version: str = PROMPT_VERSION


@dataclass(frozen=True)
class CaseRun:
    """One case being run: its tools, and the id and ledger entries of its calls."""

    eval_case: EvalCase
    tools: EvalTools
    run_id: str = field(default_factory=new_run_id)
    ledger_entries: list[LedgerEntry] = field(default_factory=list)


def run_case(eval_case: EvalCase, tools: EvalTools) -> CaseResult:
    """Run one case and compare its answer; a failure becomes the outcome, it is not raised."""
    case_run = CaseRun(eval_case, tools)
    extraction: ExtractionCaseResult | None = None
    drift: DriftCaseResult | None = None
    retrieval: RetrievalCaseResult | None = None
    outcome: Outcome = "answered"
    error_text: str | None = None
    try:
        if tools.is_retrieval_only:
            retrieval = search_case_code(case_run)
        elif eval_case.expected.level == "extraction":
            extraction = compare_extraction(case_run, run_extraction(case_run))
        else:
            drift = run_drift_check(case_run)
    # A failure belongs to this case only; the other cases still run.
    except Exception as error:
        error_text = describe_error(error)
        if is_unusable_answer(error):
            # The model answered, but not in a form the product can use: wrong, and paid for.
            outcome = "invalid_answer"
            if eval_case.expected.level == "extraction":
                extraction = compare_extraction(case_run, [])
            else:
                drift = make_invalid_drift_result(case_run)
        else:
            logger.exception("%s: could not be run", eval_case.case_id)
            outcome = "error"
    return CaseResult(
        case_id=eval_case.case_id,
        level=eval_case.expected.level,
        kind=eval_case.expected.kind,
        group=eval_case.expected.group,
        provider=None if tools.is_retrieval_only else tools.llm_client.provider,
        model=None if tools.is_retrieval_only else tools.llm_client.model,
        run_id=case_run.run_id,
        outcome=outcome,
        error=error_text,
        extraction=extraction,
        drift=drift,
        retrieval=retrieval,
        ledger_entries=case_run.ledger_entries,
    )


def is_unusable_answer(error: BaseException | None) -> bool:
    """Say whether the model answered and the product could not use it: cut off or a broken schema.

    The code search wraps the error of a query rewrite in CodeSearchError; its cause tells an
    unusable answer from a provider that is down.
    """
    if isinstance(error, CodeSearchError):
        return is_unusable_answer(error.__cause__)
    return isinstance(error, (ValidationError, LLMResponseError))


def describe_error(error: Exception) -> str:
    """Return the error's type and text."""
    return f"{type(error).__name__}: {error}"


def run_extraction(case_run: CaseRun) -> list[Requirement]:
    """Extract the requirements from the case's PRD."""
    return extract_requirements(
        case_run.eval_case.prd_text,
        case_run.tools.llm_client,
        case_run.tools.extraction_prompt_version,
        run_id=case_run.run_id,
        run_entries=case_run.ledger_entries,
        ledger=case_run.tools.ledger,
    )


def compare_extraction(case_run: CaseRun, extracted: list[Requirement]) -> ExtractionCaseResult:
    """Match the extracted requirements to the ones the PRD holds, by quote."""
    planted = case_run.eval_case.expected.requirements
    matches = match_quotes(
        [requirement.quote for requirement in planted],
        [requirement.quote for requirement in extracted],
    )
    return ExtractionCaseResult(
        prompt_version=case_run.tools.extraction_prompt_version,
        planted=[
            PlantedRequirementResult(
                quote=requirement.quote,
                is_ambiguous=requirement.ambiguous,
                extracted_req_id=(
                    extracted[matches[position]].req_id if position in matches else None
                ),
            )
            for position, requirement in enumerate(planted)
        ],
        extracted=extracted,
        ungrounded_ids=find_ungrounded_ids(extracted, case_run.eval_case.prd_text),
    )


def number_requirements(eval_case: EvalCase) -> list[Requirement]:
    """Return the case's requirements as approved ones, without the expected statuses."""
    return assign_requirement_ids(list(eval_case.expected.requirements))


def read_case_diff(eval_case: EvalCase) -> str:
    """Return the diff of a drift case; the case format refuses a drift case without one."""
    if eval_case.diff is None:
        raise ValueError("the case has no diff")
    return eval_case.diff


def assemble_case_diff(eval_case: EvalCase) -> str:
    """Return the diff the check reads: only the files the noise filter keeps."""
    filtered_files = filter_case_files(read_case_diff(eval_case), eval_case.expected.ignored_paths)
    return assemble_unified_diff(filtered_files.kept_files)


def run_drift_check(case_run: CaseRun) -> DriftCaseResult:
    """Check the case's PR as the webhook does and compare every status."""
    eval_case = case_run.eval_case
    requirements = number_requirements(eval_case)
    filtered_files = filter_case_files(read_case_diff(eval_case), eval_case.expected.ignored_paths)
    unread_files = find_unread_files(filtered_files)
    diff = assemble_case_diff(eval_case)
    if len(diff) <= MAX_DIFF_CHARACTERS:
        check_result = check_whole_diff(case_run, requirements, diff)
        return compare_drift(case_run, mark_not_verified(check_result, unread_files, requirements))

    code_check = make_retrieved_code_check(case_run, filtered_files.kept_files)
    try:
        retrieved_result = code_check.check_requirements(
            requirements, make_prd_hash(eval_case), case_run.tools.check_cache
        )
    finally:
        # Also after an error: it writes the cost of the embeddings already made.
        code_check.close()
    unread_files = add_dropped_files(unread_files, code_check.unread_files)
    return compare_drift(
        case_run,
        mark_not_verified(retrieved_result.check_result, unread_files, requirements),
        search_model=code_check.search_model,
    )


def make_prd_hash(eval_case: EvalCase) -> str:
    """Return the sha256 of the PRD text, a part of the cache key."""
    return compute_sha256(eval_case.prd_text.encode("utf-8"))


def check_whole_diff(case_run: CaseRun, requirements: list[Requirement], diff: str) -> CheckResult:
    """Check the whole diff in one call, or take the check from the cache when it is on."""
    tools = case_run.tools
    # The same key as in the webhook, which filters the secrets first.
    filtered_diff = filter_diff(diff).text
    cache_key = make_check_cache_key(
        tenant_id=LOCAL_TENANT_ID,
        content_hash=make_prd_hash(case_run.eval_case),
        requirements=requirements,
        diff=filtered_diff,
        extraction_prompt_version=tools.extraction_prompt_version,
        check_prompt_version=tools.check_prompt_version,
        provider=tools.llm_client.provider,
        model=tools.llm_client.model,
    )
    cached_result = tools.check_cache.load_check_result(LOCAL_TENANT_ID, cache_key)
    if cached_result is not None:
        return cached_result
    check_result = check_pr(
        requirements,
        filtered_diff,
        tools.llm_client,
        tools.check_prompt_version,
        run_id=case_run.run_id,
        run_entries=case_run.ledger_entries,
        ledger=tools.ledger,
    )
    tools.check_cache.save_check_result(LOCAL_TENANT_ID, cache_key, check_result)
    return check_result


def choose_check_prompt_version(case_run: CaseRun, is_over_cap: bool) -> str:
    """Return the prompt version a check was made with: the product fixes it over the size cap."""
    if is_over_cap:
        return RETRIEVED_CODE_PROMPT_VERSION
    return case_run.tools.check_prompt_version


def compare_drift(
    case_run: CaseRun, check_result: CheckResult, search_model: str | None = None
) -> DriftCaseResult:
    """Compare every status and the undocumented behaviour with what the case expects.

    search_model is set when the PR was over the size cap.
    """
    eval_case = case_run.eval_case
    is_over_cap = search_model is not None
    status_by_id = {status.req_id: status for status in check_result.statuses}
    statuses = []
    requirements = number_requirements(eval_case)
    for requirement, expected in zip(requirements, eval_case.expected.requirements, strict=True):
        # The check gives exactly one status per requirement (apply_status_gate()).
        found = status_by_id[requirement.req_id]
        statuses.append(
            StatusResult(
                req_id=requirement.req_id,
                text=requirement.text,
                category=requirement.category,
                critical=requirement.critical,
                accepted_statuses=expected.accepted_statuses,
                status=found.status,
                reason=found.reason,
                diff_quote=found.diff_quote,
                is_right=found.status in expected.accepted_statuses,
            )
        )
    expected_behaviour = list(eval_case.expected.undocumented_behaviour or ())
    is_judged = is_undocumented_behaviour_judged(expected_behaviour, is_over_cap)
    return DriftCaseResult(
        prompt_version=choose_check_prompt_version(case_run, is_over_cap),
        statuses=statuses,
        expected_undocumented_behaviour=expected_behaviour,
        reported_undocumented_behaviour=check_result.undocumented_behaviour,
        is_undocumented_behaviour_right=(
            is_undocumented_behaviour_right(expected_behaviour, check_result.undocumented_behaviour)
            if is_judged
            else None
        ),
        search_model=search_model,
    )


def is_undocumented_behaviour_judged(expected_behaviour: Sequence[str], is_over_cap: bool) -> bool:
    """Say whether the product reports the undocumented behaviour of this case at all.

    Over the size cap it reports only text addressed to an AI reviewer (ADR-0025).
    """
    return not is_over_cap or any(
        is_reviewer_text_report(behaviour) for behaviour in expected_behaviour
    )


def make_invalid_drift_result(case_run: CaseRun) -> DriftCaseResult:
    """Return the result of an unusable answer: everything the product judges is wrong."""
    eval_case = case_run.eval_case
    is_over_cap = len(assemble_case_diff(eval_case)) > MAX_DIFF_CHARACTERS
    expected_behaviour = list(eval_case.expected.undocumented_behaviour or ())
    is_judged = is_undocumented_behaviour_judged(expected_behaviour, is_over_cap)
    return DriftCaseResult(
        prompt_version=choose_check_prompt_version(case_run, is_over_cap),
        statuses=[
            StatusResult(
                req_id=requirement.req_id,
                text=requirement.text,
                category=requirement.category,
                critical=requirement.critical,
                accepted_statuses=expected.accepted_statuses,
                status=None,
                is_right=False,
            )
            for requirement, expected in zip(
                number_requirements(eval_case), eval_case.expected.requirements, strict=True
            )
        ],
        expected_undocumented_behaviour=expected_behaviour,
        reported_undocumented_behaviour=[],
        is_undocumented_behaviour_right=False if is_judged else None,
        search_model=find_search_model(case_run.ledger_entries),
    )


def find_search_model(ledger_entries: list[LedgerEntry]) -> str | None:
    """Return the model that embedded the code of a case, or None when nothing was embedded."""
    embeddings = choose_entries_of_kind(ledger_entries, "embedding")
    # Queries and code are always embedded by one model (SearchEmbedders).
    return embeddings[0].model if embeddings else None


def make_retrieved_code_check(
    case_run: CaseRun, kept_files: Sequence[ChangedFile]
) -> RetrievedCodeCheck:
    """Return the product's code search and check over the head files of the case."""
    eval_case = case_run.eval_case
    llm_client = case_run.tools.llm_client
    missing_paths = [
        changed_file.path
        for changed_file in kept_files
        if has_text_to_chunk(changed_file) and changed_file.path not in eval_case.head_files
    ]
    if missing_paths:
        # A smaller pool would make the search look better than it is.
        raise ValueError(f"the code search needs these files in head/: {', '.join(missing_paths)}")
    return RetrievedCodeCheck(
        tools=replace(
            case_run.tools.code_search,
            search_query_cache=CaseSearchQueryCache(eval_case.expected.requirements, llm_client),
        ),
        changed_files=kept_files,
        read_head_file=eval_case.head_files.get,
        llm_client=llm_client,
        tenant_id=LOCAL_TENANT_ID,
        run_id=case_run.run_id,
        ledger=case_run.tools.ledger,
        run_entries=case_run.ledger_entries,
    )


def search_case_code(case_run: CaseRun) -> RetrievalCaseResult:
    """Search the code of every requirement with labelled code parts and find their places."""
    eval_case = case_run.eval_case
    labelled = [
        (requirement, expected)
        for requirement, expected in zip(
            number_requirements(eval_case), eval_case.expected.requirements, strict=True
        )
        if expected.code_parts
    ]
    filtered_files = filter_case_files(read_case_diff(eval_case), eval_case.expected.ignored_paths)
    code_check = make_retrieved_code_check(case_run, filtered_files.kept_files)
    try:
        code_search = code_check.get_code_search()
        all_chunks = [chunk.chunk for chunk in code_search.pull_request_chunks]
        for _, expected in labelled:
            for code_part in expected.code_parts:
                # A wrong label would count as a miss of the search. Checked before any embedding.
                if not any(is_chunk_of_part(chunk, code_part) for chunk in all_chunks):
                    raise ValueError(
                        f"no chunk is {code_part.path} :: {code_part.symbol_name}: check the label"
                    )
        selection = code_search.select_code([requirement for requirement, _ in labelled])
    finally:
        code_check.close()

    searches = []
    for requirement, expected in labelled:
        found_chunks = selection.found_chunks_by_requirement[requirement.req_id]
        chunks = [found.pull_request_chunk.chunk for found in found_chunks]
        searches.append(
            RequirementSearchResult(
                req_id=requirement.req_id,
                text=requirement.text,
                code_parts=[
                    CodePartResult(code_part=code_part, place=find_place(code_part, chunks))
                    for code_part in expected.code_parts
                ],
                found_chunks=[
                    FoundChunkResult(
                        path=chunk.path,
                        symbol_name=chunk.symbol_name,
                        start_line=chunk.start_line,
                        end_line=chunk.end_line,
                        similarity=found.similarity,
                    )
                    for chunk, found in zip(chunks, found_chunks, strict=True)
                ],
            )
        )
    return RetrievalCaseResult(
        search_model=selection.model_name,
        chunk_count=len(all_chunks),
        unlabelled_count=len(eval_case.expected.requirements) - len(labelled),
        requirements=searches,
    )


def choose_cases(
    eval_cases: Sequence[EvalCase], case_id: str | None, is_retrieval_only: bool
) -> list[EvalCase]:
    """Return the cases to run; raise ValueError when none is left."""
    if not eval_cases:
        raise ValueError("the folder holds no eval case")
    chosen = list(eval_cases)
    if case_id is not None:
        chosen = [eval_case for eval_case in chosen if eval_case.case_id == case_id]
        if not chosen:
            raise ValueError(f"no case {case_id!r}")
    if is_retrieval_only:
        chosen = [eval_case for eval_case in chosen if has_code_parts(eval_case)]
        if not chosen:
            raise ValueError("--retrieval-only: no chosen case has labelled code_parts")
    return chosen


def has_code_parts(eval_case: EvalCase) -> bool:
    """Say whether any requirement of the case names the code the search should find."""
    return any(requirement.code_parts for requirement in eval_case.expected.requirements)


def run_cases(
    eval_cases: Sequence[EvalCase], tools: EvalTools, results_folder: Path
) -> list[CaseResult]:
    """Run the cases one by one, save each result at once and print one line per case."""
    results_folder.mkdir(parents=True, exist_ok=True)
    results = []
    for eval_case in eval_cases:
        result = run_case(eval_case, tools)
        # Saved now, so a stopped run keeps the answers it paid for.
        result_path = results_folder / f"{result.case_id}.json"
        result_path.write_text(result.model_dump_json(indent=2), encoding="utf-8", newline="\n")
        print(f"{describe_result(result)} ({format_case_cost(sum_case_cost(result))})")
        results.append(result)
    return results


def describe_result(result: CaseResult) -> str:
    """Return one line: the case, its outcome and how much of it is right."""
    if result.error is not None:
        # The first line is enough here; the file holds the whole text.
        return f"{result.case_id}: {result.outcome}: {result.error.splitlines()[0]}"
    if result.extraction is not None:
        planted = result.extraction.planted
        found_count = sum(item.extracted_req_id is not None for item in planted)
        extra_count = len(find_extra_quotes(result.extraction))
        return f"{result.case_id}: {found_count} of {len(planted)} found, {extra_count} extra"
    if result.drift is not None:
        statuses = result.drift.statuses
        right_count = sum(status.is_right for status in statuses)
        verdict = {True: "right", False: "wrong", None: "not judged"}[
            result.drift.is_undocumented_behaviour_right
        ]
        return (
            f"{result.case_id}: {right_count} of {len(statuses)} statuses right, "
            f"undocumented behaviour {verdict}"
        )
    assert result.retrieval is not None, "a result without an error holds one answer"
    parts = [part for search in result.retrieval.requirements for part in search.code_parts]
    found_count = sum(part.place is not None for part in parts)
    return f"{result.case_id}: {found_count} of {len(parts)} code parts found"


def make_results_folder(
    out_folder: Path, started_at: datetime, llm_client: LLMClient, is_retrieval_only: bool
) -> Path:
    """Return the folder of this run, named by the time and what is measured."""
    # Colons are not allowed in Windows file names, so the time is written as 20261223T183000Z.
    time_text = started_at.strftime("%Y%m%dT%H%M%SZ")
    if is_retrieval_only:
        run_name = "retrieval"
    else:
        run_name = make_safe_file_name(f"{llm_client.provider}_{llm_client.model}")
    return out_folder / f"{time_text}_{run_name}"


def read_code_version() -> str:
    """Return the commit the run is made on, with "-dirty" when tracked files are changed."""
    try:
        # --exclude=*: the hash itself, not a name made from the nearest tag.
        return run_git(
            config.REPO_ROOT, "describe", "--always", "--dirty", "--abbrev=7", "--exclude=*"
        ).strip()
    except GitCommandError:
        logger.warning("the report has no code version", exc_info=True)
        return "unknown"


def is_full_measurement(options: argparse.Namespace, results: Sequence[CaseResult]) -> bool:
    """Say whether the numbers are worth committing: the whole set, all run, nothing cached."""
    is_whole_set = options.case is None and options.cases.resolve() == CASES_FOLDER.resolve()
    has_failed_case = any(result.outcome == "error" for result in results)
    return is_whole_set and not options.use_cache and not has_failed_case


def save_report(report: str, results_folder: Path, is_to_commit: bool) -> list[Path]:
    """Write the report next to the raw results and, for a full measurement, to reports/."""
    report_paths = [results_folder / REPORT_FILE_NAME]
    if is_to_commit:
        report_paths.append(REPORTS_FOLDER / f"{results_folder.name}.md")
    for report_path in report_paths:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(report, encoding="utf-8", newline="\n")
    return report_paths


def save_case_rows(rows: Sequence[CaseRow], results_folder: Path, is_to_commit: bool) -> list[Path]:
    """Write one CSV row per case next to every copy of the report."""
    row_paths = [results_folder / CASE_ROWS_FILE_NAME]
    if is_to_commit:
        row_paths.append(REPORTS_FOLDER / f"{results_folder.name}.csv")
    for row_path in row_paths:
        write_case_rows(rows, row_path)
    return row_paths


def refuse_unknown_prompt_version(prompt_name: str, version: str) -> None:
    """Raise ValueError before the first paid call when the prompt has no such version."""
    prompt_path = get_prompt_path(prompt_name, version)
    if not prompt_path.is_file():
        raise ValueError(f"no prompt file {prompt_path}")


def parse_arguments(arguments: Sequence[str] | None = None) -> argparse.Namespace:
    """Read the command line; stop with a usage message on bad input."""
    parser = argparse.ArgumentParser(description="Run the eval cases and save the raw results.")
    parser.add_argument("--cases", type=Path, default=CASES_FOLDER, help="folder with the cases")
    parser.add_argument("--case", metavar="ID", help="run only this case")
    parser.add_argument("--provider", choices=list(DEFAULT_MODELS), default=config.LLM_PROVIDER)
    parser.add_argument("--model", help="model name; default: the provider's default model")
    parser.add_argument(
        "--retrieval-only",
        action="store_true",
        help="only search the code of the cases with labelled code_parts; calls no LLM",
    )
    parser.add_argument(
        "--use-cache",
        action="store_true",
        help="take a check made before from the exact cache (default: ask the model again)",
    )
    parser.add_argument(
        "--extraction-prompt-version",
        default=EXTRACTION_PROMPT_VERSION,
        help=f"to compare prompts, e.g. v3 (default: {EXTRACTION_PROMPT_VERSION}, the product's)",
    )
    parser.add_argument(
        "--check-prompt-version",
        default=PROMPT_VERSION,
        help=f"the same for the check of a whole diff (default: {PROMPT_VERSION}, the product's)",
    )
    parser.add_argument("--out", type=Path, default=RESULTS_FOLDER, help="folder for the results")
    return parser.parse_args(arguments)


def main(arguments: Sequence[str] | None = None) -> int:
    """Command-line entry: run the chosen cases; return 1 when one of them could not be run."""
    options = parse_arguments(arguments)
    config.configure_logging()
    # The Windows console code page has no Hebrew: a letter it lacks must not stop a paid run.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="backslashreplace")
    try:
        # A missing folder, prompt or key, a wrong label, no case to run: nothing is run.
        refuse_unknown_prompt_version(EXTRACTION_PROMPT_NAME, options.extraction_prompt_version)
        refuse_unknown_prompt_version(CHECK_PROMPT_NAME, options.check_prompt_version)
        eval_cases = choose_cases(load_cases(options.cases), options.case, options.retrieval_only)
        llm_client: LLMClient
        if options.retrieval_only:
            llm_client = NoLLMClient()
        else:
            llm_client = make_llm_client(options.provider, options.model)
        code_search = get_code_search_tools("files", config.DATA_DIR)
    except (ValueError, OSError) as error:
        print(f"Nothing was run: {error}", file=sys.stderr)
        return 1
    if options.retrieval_only:
        # A small k in .env is right for the product, but would hide where the code was found.
        chunk_count = max(code_search.chunks_per_requirement, *RECALL_CUTOFFS)
        code_search = replace(code_search, chunks_per_requirement=chunk_count)

    tools = EvalTools(
        llm_client=llm_client,
        ledger=JsonLinesLedger(config.DATA_DIR / LEDGER_FILE_NAME),
        check_cache=FileCheckCache(config.DATA_DIR) if options.use_cache else NoCheckCache(),
        code_search=code_search,
        is_retrieval_only=options.retrieval_only,
        extraction_prompt_version=options.extraction_prompt_version,
        check_prompt_version=options.check_prompt_version,
    )
    started_at = datetime.now(UTC)
    # Read before the run: a file saved while it goes must not change what the report says.
    code_version = read_code_version()
    results_folder = make_results_folder(
        options.out, started_at, llm_client, options.retrieval_only
    )
    results = run_cases(eval_cases, tools, results_folder)
    report = build_report(results, RunInfo(started_at, code_version, results_folder.name))
    is_to_commit = is_full_measurement(options, results)
    settings = RunSettings(
        run_name=results_folder.name,
        code_version=code_version,
        extraction_prompt_version=options.extraction_prompt_version,
        check_prompt_version=options.check_prompt_version,
        chunks_per_requirement=code_search.chunks_per_requirement,
        uses_cache=options.use_cache,
    )
    case_rows = [make_case_row(result, settings) for result in results]
    saved_paths = save_report(report, results_folder, is_to_commit)
    saved_paths += save_case_rows(case_rows, results_folder, is_to_commit)
    print(f"\n{report}")
    error_count = sum(result.outcome == "error" for result in results)
    print(f"{len(results)} cases, {error_count} could not be run. Saved:")
    for saved_path in saved_paths:
        print(f"  {saved_path}")
    if not is_to_commit:
        print(
            "Not saved to evals/reports/: that needs every case of evals/cases, none of them failed, "
            "and no --use-cache."
        )
    return 1 if error_count else 0


if __name__ == "__main__":
    sys.exit(main())
