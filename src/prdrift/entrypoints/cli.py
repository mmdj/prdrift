"""Command-line interface: the only entry point of PRDrift for now.

Usage:
    prdrift ingest cases/prd_discount.docx --provider groq
    prdrift ingest cases/prd_discount.docx --name discounts
    prdrift ingest --jira DRIFT-41
    prdrift approve discounts
    prdrift approve discounts --all
    prdrift approve discounts REQ-003 REQ-004
    prdrift reject discounts REQ-006 --reason "a goal, not a rule"
    prdrift checklist discounts
    prdrift checklist discounts --version 1 --out checklist.md
    prdrift check cases/criteria.md --diff cases/case3.diff
    prdrift check cases/criteria.md --repo ../drift-sandbox --base main --head case4-wrong-rate
    prdrift ledger
    prdrift import-ledger
    prdrift config --file cases/prdrift.yml

Exit codes: 0 success, 1 an error while working (git, the model's answer, bad input data),
2 a wrong command line (argparse).
"""

import argparse
import getpass
import io
import logging
import sys
from pathlib import Path

import yaml
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError, ProgrammingError

from prdrift import config
from prdrift.adapters.documents.snapshot_readers import SNAPSHOT_READERS
from prdrift.adapters.llm.factory import DEFAULT_MODELS, list_ready_providers, make_llm_client
from prdrift.adapters.storage.factory import (
    connect_to_database,
    make_ledger,
    make_pull_request_lock,
    make_run_history,
    make_snapshot_store,
)
from prdrift.adapters.storage.postgres_records import PostgresLedger
from prdrift.adapters.trackers.jira import read_jira_task
from prdrift.adapters.vcs.local_git import GitCommandError, get_code_change
from prdrift.application.accounting import (
    LEDGER_FILE_NAME,
    LOCAL_TENANT_ID,
    CallKind,
    LedgerEntry,
    LedgerTotals,
    choose_entries_of_kind,
    iterate_ledger_entries,
    new_run_id,
    sum_ledger_entries,
)
from prdrift.application.check_pr import check_pr
from prdrift.application.ingest_document import IngestResult, ingest_document, ingest_snapshot
from prdrift.application.living_checklist import ChecklistError, load_checklist
from prdrift.application.llm_client import (
    LLMClient,
    LLMProviderError,
    LLMResponseError,
    LLMTimeoutError,
)
from prdrift.application.requirement_decisions import (
    DecisionError,
    choose_decided_requirements,
    describe_decision,
    review_newest_version,
)
from prdrift.application.snapshot_store import DocumentKey, DocumentReviewState, SnapshotStore
from prdrift.application.task_documents import (
    MissingDoneWhenError,
    TrackerError,
    build_task_snapshot,
    check_jira_issue_key,
    make_jira_document_name,
)
from prdrift.application.triggers import MAX_REASON_CHARACTERS, DecisionCommand
from prdrift.domain.checklist_markdown import render_checklist_markdown
from prdrift.domain.cost import format_cost
from prdrift.domain.grounding import separate_ungrounded
from prdrift.domain.models import (
    CheckResult,
    Decision,
    Requirement,
    RequirementDecision,
    RequirementReview,
)
from prdrift.domain.requirement_review import review_requirements
from prdrift.domain.requirements import collapse_whitespace

logger = logging.getLogger(__name__)

# Errors that mean "this run failed", not "the program has a bug": the user gets one line and
# exit code 1. pydantic's ValidationError is a ValueError too; it is listed for the reader.
# LLMProviderError (bad key, provider down, no answer in time) is the same kind of failure, so it
# is here as well. config.RepositoryConfigError (a broken .prdrift.yml) is a ValueError too.
# OperationalError: PRDRIFT_STORAGE=postgres and the database is down or refuses the login.
# ProgrammingError: the database has no PRDrift tables yet (the migrations were not run).
# TimeoutError: another run held the document's lock longer than the wait limit.
# TrackerError: Jira refused the login, has no such card or did not answer.
# MissingDoneWhenError (a ValueError): the card has no "Done when" section.
# ChecklistError: "prdrift checklist" of an unknown document or version, or a file it cannot write.
EXPECTED_ERRORS = (
    TrackerError,
    ChecklistError,
    GitCommandError,
    OperationalError,
    ProgrammingError,
    TimeoutError,
    LLMResponseError,
    LLMProviderError,
    ValidationError,
    ValueError,
    DecisionError,
)


def build_parser() -> argparse.ArgumentParser:
    """Describe the subcommands and their arguments; argparse builds --help from this."""
    parser = argparse.ArgumentParser(
        prog="prdrift", description="Check a pull request against its PRD requirements."
    )
    subcommands = parser.add_subparsers(dest="command", required=True)

    ingest_parser = subcommands.add_parser(
        "ingest", help="read a PRD and extract its requirements (stored, reused next time)"
    )
    # The PRD file is optional here: --jira reads a card instead (check_arguments() wants one).
    add_prd_and_model_arguments(ingest_parser, is_prd_required=False)
    ingest_parser.add_argument(
        "--jira",
        metavar="KEY",
        type=read_jira_key_argument,
        help=(
            "read the 'Done when' section of this Jira card (e.g. DRIFT-41) instead of a file; "
            "registered as 'jira:{KEY}'"
        ),
    )
    ingest_parser.add_argument(
        "--name",
        help=(
            "register the PRD under this name, for 'document: {name}' in .prdrift.yml; "
            "the same name again stores a new version (default: the file name)"
        ),
    )

    approve_parser = subcommands.add_parser(
        "approve",
        help="decide on each new or reworded requirement of a registered document (accepted "
        "ones are checked in PRs)",
    )
    approve_parser.add_argument("name", help="the name the document was registered under")
    approve_parser.add_argument(
        "req_ids",
        nargs="*",
        metavar="REQ-ID",
        help="accept only these requirements, with no questions (also one decided before)",
    )
    approve_parser.add_argument(
        "--all", action="store_true", help="also list the requirements accepted already"
    )

    reject_parser = subcommands.add_parser(
        "reject",
        help="mark requirements of a registered document as not a requirement: never checked",
    )
    reject_parser.add_argument("name", help="the name the document was registered under")
    reject_parser.add_argument("req_ids", nargs="+", metavar="REQ-ID", help="the requirements")
    reject_parser.add_argument(
        "--reason", help="why it is not a requirement, for whoever asks later"
    )

    checklist_parser = subcommands.add_parser(
        "checklist",
        help="print the living requirements checklist of a registered document as Markdown",
    )
    checklist_parser.add_argument("name", help="the name the document was registered under")
    checklist_parser.add_argument(
        "--out", type=Path, help="write the Markdown to this file (UTF-8) instead of printing it"
    )
    checklist_parser.add_argument(
        "--version",
        type=read_version_argument,
        metavar="N",
        help="build it for an older approved version (default: the newest version)",
    )

    check_parser = subcommands.add_parser(
        "check", help="check a code change against the requirements of a PRD"
    )
    add_prd_and_model_arguments(check_parser)
    # Exactly one source of the diff: a saved file or a local git repository.
    diff_source = check_parser.add_mutually_exclusive_group(required=True)
    diff_source.add_argument("--diff", type=Path, help="a saved unified diff file")
    diff_source.add_argument("--repo", type=Path, help="a local git repository")
    check_parser.add_argument("--base", help="base branch, with --repo (e.g. main)")
    check_parser.add_argument("--head", help="PR branch, with --repo")

    subcommands.add_parser("ledger", help="sum the LLM ledger per provider and model")
    subcommands.add_parser(
        "import-ledger",
        help="copy data/ledger.jsonl into the database ledger once (PRDRIFT_STORAGE=postgres); "
        "lines already there are skipped",
    )

    config_parser = subcommands.add_parser(
        "config", help="show the repository settings with defaults filled in, or what is wrong"
    )
    config_parser.add_argument(
        "--file",
        type=Path,
        # Relative, so it is read from the folder the command runs in: the repository root.
        default=Path(config.REPOSITORY_CONFIG_FILE_NAME),
        help=f"the settings file (default: {config.REPOSITORY_CONFIG_FILE_NAME})",
    )
    return parser


def add_prd_and_model_arguments(
    parser: argparse.ArgumentParser, is_prd_required: bool = True
) -> None:
    """Add the PRD path and the --provider / --model options shared by ingest and check."""
    if is_prd_required:
        parser.add_argument("prd", type=Path, help="the PRD file (.docx or .md)")
    else:
        # nargs="?" makes the positional argument optional; it is None when not given.
        parser.add_argument("prd", type=Path, nargs="?", help="the PRD file (.docx or .md)")
    parser.add_argument(
        "--provider",
        choices=list(DEFAULT_MODELS),
        # The environment value is not checked against choices by argparse; a typo there is
        # caught by make_llm_client() with a message that names PRDRIFT_LLM_PROVIDER.
        default=config.LLM_PROVIDER,
        help=f"LLM provider (default: PRDRIFT_LLM_PROVIDER or {config.DEFAULT_LLM_PROVIDER})",
    )
    parser.add_argument("--model", help="model name (default: the provider's default model)")


def check_arguments(parser: argparse.ArgumentParser, arguments: argparse.Namespace) -> None:
    """Fail fast on input argparse cannot check by itself; parser.error() exits with code 2."""
    if arguments.command == "ingest" and arguments.jira is not None:
        check_jira_arguments(parser, arguments)
        return
    if arguments.prd is None:
        parser.error("give a PRD file or --jira {KEY}")
    if not arguments.prd.is_file():
        parser.error(f"PRD file not found: {arguments.prd}")
    if arguments.command == "ingest":
        check_document_name_argument(parser, arguments.name)
        return
    if arguments.repo is not None:
        if arguments.base is None or arguments.head is None:
            parser.error("--repo needs both --base and --head")
        if not arguments.repo.is_dir():
            parser.error(f"repository folder not found: {arguments.repo}")
    else:
        if arguments.base is not None or arguments.head is not None:
            parser.error("--base and --head work only with --repo")
        if not arguments.diff.is_file():
            parser.error(f"diff file not found: {arguments.diff}")


def read_jira_key_argument(text: str) -> str:
    """Return the --jira value as a Jira key in capitals; argparse exits with code 2 on a bad one."""
    # "drift-41" is the same key; Jira itself shows keys in capitals.
    key = text.upper()
    try:
        return check_jira_issue_key(key)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def read_version_argument(text: str) -> int:
    """Return the --version value as a number from 1; argparse exits with code 2 on another one."""
    # Only ASCII digits: int() also reads a sign, spaces and the digits of other scripts.
    if not (text.isascii() and text.isdecimal()) or int(text) < 1:
        raise argparse.ArgumentTypeError(f"a version is a number from 1, not {text!r}")
    return int(text)


def check_jira_arguments(parser: argparse.ArgumentParser, arguments: argparse.Namespace) -> None:
    """Fail fast on a wrong "ingest --jira" line; parser.error() exits with code 2."""
    if arguments.prd is not None:
        parser.error("give either a PRD file or --jira, not both")
    if arguments.name is not None:
        # The name is always "jira:{KEY}", so the PR of that card can find it (F-06).
        parser.error("--jira registers the card as 'jira:{KEY}'; --name cannot be used with it")
    if config.STORAGE != "postgres":
        # Files keep no document names, so "jira:{KEY}" could never be approved or found.
        parser.error("--jira needs PRDRIFT_STORAGE=postgres: file storage keeps no document names")


def check_document_name_argument(parser: argparse.ArgumentParser, name: str | None) -> None:
    """Fail fast on a --name that cannot be registered; parser.error() exits with code 2."""
    if name is None:
        return
    # The same rule as a "document:" entry in .prdrift.yml, so every registered name can be used
    # there.
    try:
        config.check_document_name(name)
    except ValueError as error:
        parser.error(f"--name {error}")
    if config.STORAGE != "postgres":
        # Files keep no document names, so the name would be lost without a word.
        parser.error("--name needs PRDRIFT_STORAGE=postgres: file storage keeps no document names")


def choose_document_name(prd_path: Path, name: str | None) -> str:
    """Return the name the PRD is stored under: --name, or else the file name (docs/USAGE.md)."""
    # The file name, not the whole path: "prdrift ingest cases/prd.md" and, from another folder,
    # "prdrift ingest ../cases/prd.md" must reach the same document.
    if name is None:
        return prd_path.name
    else:
        return name


def format_flags(requirement: Requirement) -> str:
    """Return the set flags as 'critical,ambiguous', or '-' when none is set."""
    flags = []
    if requirement.critical:
        flags.append("critical")
    if requirement.ambiguous:
        flags.append("ambiguous")
    return ",".join(flags) or "-"


def describe_step(is_reused: bool) -> str:
    """Return "reused" or "new" for the summary line."""
    return "reused" if is_reused else "new"


def format_run_summary(run_id: str, totals: LedgerTotals, provider: str, model: str) -> str:
    """Return the last line of a check: tokens, time and money of one run."""
    seconds = totals.total_duration_ms / 1000
    return (
        f"run {run_id}: {totals.input_tokens} in / {totals.output_tokens} out tokens, "
        f"{seconds:.1f} s, {format_cost(totals.cost_usd, provider, model)}"
    )


def format_embedding_summary(embedding_entries: list[LedgerEntry]) -> str:
    """Return the line of a run's embeddings, apart from its LLM calls (ADR-0023 point 8).

    The local model counts no tokens: the line says so instead of "0 in tokens", which would read
    as a count.
    """
    totals = sum_ledger_entries(embedding_entries)
    provider = embedding_entries[0].provider
    model = embedding_entries[0].model
    if all(entry.input_tokens is None for entry in embedding_entries):
        token_text = "tokens not counted"
    else:
        token_text = f"{totals.input_tokens} in tokens"
    if any(entry.token_count_note for entry in embedding_entries):
        token_text += " (estimated)"
    seconds = totals.total_duration_ms / 1000
    return (
        f"embeddings ({provider}/{model}): {token_text}, {seconds:.1f} s, "
        f"{format_cost(totals.cost_usd, provider, model)}"
    )


def ingest_prd(prd_path: Path, llm_client: LLMClient, document_name: str) -> IngestResult:
    """Ingest one PRD as a version of the named document, in the storage PRDRIFT_STORAGE names."""
    # Built on every call, not at import: tests replace config.DATA_DIR before they run a command.
    snapshot_store = make_snapshot_store(config.STORAGE, config.DATA_DIR)
    # No run_entries kept: a new extraction's cost is in the ledger under its own run id.
    return ingest_document(
        prd_path,
        llm_client,
        ledger=make_ledger(config.STORAGE, config.DATA_DIR),
        # A document of the CLI belongs to no repository (ADR-0017).
        document=DocumentKey(name=document_name),
        snapshot_store=snapshot_store,
        snapshot_readers=SNAPSHOT_READERS,
        tenant_id=LOCAL_TENANT_ID,
        run_entries=[],
        # With PRDRIFT_STORAGE=postgres an advisory lock: two commands that ingest one document
        # name (an "ingest" and a "check" in two terminals) wait for each other. A server run
        # never takes this key: a prd: file of a repository is another document. The file storage
        # gets a lock of this process only.
        ingest_lock=make_pull_request_lock(config.STORAGE),
    )


def ingest_jira_card(key: str, llm_client: LLMClient) -> IngestResult:
    """Read the card's "Done when" section and ingest it as document "jira:{key}"."""
    task = read_jira_task(config.read_jira_settings(), key)
    # Raises before the lock and before any LLM call when the card has no "Done when" section.
    snapshot = build_task_snapshot(task)
    # The same storage and lock as ingest_prd(): a card is one more kind of document.
    return ingest_snapshot(
        snapshot,
        llm_client,
        ledger=make_ledger(config.STORAGE, config.DATA_DIR),
        document=DocumentKey(name=make_jira_document_name(key)),
        snapshot_store=make_snapshot_store(config.STORAGE, config.DATA_DIR),
        tenant_id=LOCAL_TENANT_ID,
        run_entries=[],
        ingest_lock=make_pull_request_lock(config.STORAGE),
    )


def run_ingest(arguments: argparse.Namespace) -> None:
    """Ingest one PRD or Jira card and print its requirements and what was reused."""
    llm_client = make_llm_client(arguments.provider, arguments.model)
    # ingest prints no cost: a new extraction's cost is in the ledger, so its entry is not used.
    if arguments.jira is not None:
        result = ingest_jira_card(arguments.jira, llm_client)
    else:
        document_name = choose_document_name(arguments.prd, arguments.name)
        result = ingest_prd(arguments.prd, llm_client, document_name)

    for requirement in result.requirements:
        anchor_id = requirement.anchor_id or "-"
        print(
            f"{requirement.req_id} | {requirement.category} | {format_flags(requirement)} | "
            f"{anchor_id} | {requirement.text}"
        )
    ungrounded = ", ".join(result.ungrounded_ids) or "none"
    print(
        f"snapshot: {describe_step(result.reused_snapshot)}"
        f" | requirements: {describe_step(result.reused_requirements)}"
        f" | ungrounded: {ungrounded}"
    )
    if result.ungrounded_ids:
        print(UNGROUNDED_NOTE)
    if result.snapshot.source_kind == "jira":
        print(JIRA_SOURCE_NOTE.format(key=result.snapshot.source_name))


# Said when the list has ungrounded ids: the word alone does not tell what follows from it.
UNGROUNDED_NOTE = (
    "ungrounded: the quote is not in the document word for word, so the requirement is never "
    "checked and cannot be accepted"
)
# Said after every list from a Jira card (PRD F-05): a person reads them before they are checked.
JIRA_SOURCE_NOTE = (
    "source: Jira card {key}, 'Done when' section; requirements AI-extracted from task text, "
    "not written by a human"
)


# One key per answer to a requirement question; anything else skips the requirement.
ANSWER_HELP = "[a]ccept, [r] not a requirement, [s]kip, accept [A]ll remaining, [q]uit"


def format_requirement_line(label: str, requirement: Requirement) -> str:
    """Return one line of the approval view: label, id, category, flags and text."""
    return (
        f"  {label:<9} {requirement.req_id} | {requirement.category} | "
        f"{format_flags(requirement)} | {requirement.text}"
    )


def describe_missing_quote(requirement: Requirement) -> str:
    """Return the words that say the quote of a requirement is not in the PRD, with the quote."""
    return f'its quote is not in the PRD: "{collapse_whitespace(requirement.quote)}"'


def load_review_state(snapshot_store: SnapshotStore, name: str) -> DocumentReviewState:
    """Return the newest set and the decisions of a registered document; ValueError if unknown."""
    review_state = snapshot_store.load_document_review(LOCAL_TENANT_ID, DocumentKey(name=name))
    if review_state is None:
        raise ValueError(
            f"no document is registered under the name {name!r}; "
            f"register it with 'prdrift ingest {{file}} --name {name}'"
        )
    return review_state


def print_review_summary(
    name: str, version_number: int, review: RequirementReview, is_listing_all: bool
) -> None:
    """Print the counts, those in force with --all, new readings, lost and ungrounded ones."""
    print(
        f"{name} version {version_number}: {len(review.checked)} checked, "
        f"{len(review.waiting)} waiting, {len(review.not_a_requirement)} not a requirement, "
        f"{len(review.new_readings)} read anew, {len(review.lost)} lost, "
        f"{len(review.ungrounded)} without a quote in the PRD"
    )
    if is_listing_all:
        for requirement in review.accepted:
            print(format_requirement_line("accepted", requirement))
        for requirement in review.not_a_requirement:
            print(format_requirement_line("not a req", requirement))
    # Nothing to decide below: the accepted content stays checked, these are only told.
    for reading in review.new_readings:
        print(format_requirement_line("read anew", reading.after))
        print(f"            still checked as accepted: {reading.before.text}")
    for requirement in review.lost:
        print(format_requirement_line("lost", requirement))
        print("            still checked; the PRD has its sentence, the new extraction dropped it")
    for requirement in review.ungrounded:
        print(format_requirement_line("no quote", requirement))
        print(f"            not checked, cannot be accepted; {describe_missing_quote(requirement)}")


def ask_answer(question: str) -> str:
    """Return the answer to one question, or "q" when there is no console to answer on."""
    try:
        return input(question).strip()
    except EOFError:
        # No console (a script or CI): nothing more is decided without a person.
        return "q"


def ask_decisions(review: RequirementReview) -> list[RequirementDecision]:
    """Ask about every waiting requirement and return the decisions, in the order asked."""
    waiting = review.waiting
    decisions = []
    is_accepting_the_rest = False
    for number, requirement in enumerate(waiting, start=1):
        print(f"[{number}/{len(waiting)}]")
        print(format_requirement_line("new", requirement))
        print(f'            quote: "{requirement.quote}"')
        if is_accepting_the_rest:
            decisions.append(RequirementDecision(requirement=requirement, decision="accepted"))
            continue
        # "A" and "a" mean different things, so the case of the answer counts.
        answer = ask_answer(f"  {ANSWER_HELP}: ")
        if answer == "q":
            break
        if answer == "A":
            is_accepting_the_rest = True
            decisions.append(RequirementDecision(requirement=requirement, decision="accepted"))
        elif answer == "a":
            decisions.append(RequirementDecision(requirement=requirement, decision="accepted"))
        elif answer == "r":
            # Optional: the person who asks later sees why it is not a requirement.
            reason: str | None = ask_answer("  why (optional, Enter to skip): ")
            if reason in ("", "q"):
                reason = None
            decisions.append(
                RequirementDecision(
                    requirement=requirement, decision="not_a_requirement", reason=reason
                )
            )
        elif answer != "s":
            print("  not understood: skipped")
    return decisions


def decide_by_ids(name: str, decision: Decision, req_ids: list[str], reason: str | None) -> None:
    """Store one decision on the named requirements, with no questions, and print what changed.

    The same rules as "/drift approve" and "/drift reject" in a PR (application/requirement_
    decisions.py): ids of the newest version or lost ones, an id with this decision already is
    not stored again, a decision on an accepted one changes the PM's mind.
    """
    if reason is not None:
        reason = reason[:MAX_REASON_CHARACTERS]
    command = DecisionCommand(
        decision=decision,
        document_name=name,
        req_ids=tuple(req_id.upper() for req_id in req_ids),
        reason=reason,
    )
    snapshot_store = make_snapshot_store(config.STORAGE, config.DATA_DIR)
    review_state = load_review_state(snapshot_store, name)
    newest = review_state.newest
    decided, decided_already = choose_decided_requirements(
        command, review_newest_version(review_state), newest.requirements
    )
    if decided:
        decisions = [
            RequirementDecision(requirement=requirement, decision=decision, reason=reason)
            for requirement in decided
        ]
        snapshot_store.save_requirement_decisions(
            LOCAL_TENANT_ID, newest.set_id, decisions, getpass.getuser(), "cli"
        )
    print(describe_decision(command, newest.version_number, decided, decided_already))


def run_reject(arguments: argparse.Namespace) -> None:
    """Mark the named requirements as not a requirement (F-04, ADR-0018)."""
    decide_by_ids(arguments.name, "not_a_requirement", arguments.req_ids, arguments.reason)


def run_approve(arguments: argparse.Namespace) -> None:
    """Ask a decision on each new requirement of a document and store them (F-04, ADR-0018)."""
    name = arguments.name
    if arguments.req_ids:
        decide_by_ids(name, "accepted", arguments.req_ids, reason=None)
        return
    snapshot_store = make_snapshot_store(config.STORAGE, config.DATA_DIR)
    review_state = load_review_state(snapshot_store, name)
    newest = review_state.newest
    review = review_requirements(
        newest.requirements, review_state.decisions, newest.snapshot.markdown
    )
    print_review_summary(name, newest.version_number, review, arguments.all)
    if newest.snapshot.source_kind == "jira":
        print(JIRA_SOURCE_NOTE.format(key=newest.snapshot.source_name))
    if not review.waiting:
        print("nothing waits for a decision")
        return

    decisions = ask_decisions(review)
    if not decisions:
        print("nothing decided")
        return
    # The set shown above, by its id: a decision belongs to exactly the content the person saw.
    snapshot_store.save_requirement_decisions(
        LOCAL_TENANT_ID, newest.set_id, decisions, getpass.getuser(), "cli"
    )
    accepted_count = sum(1 for decision in decisions if decision.decision == "accepted")
    print(
        f"saved: {accepted_count} accepted, {len(decisions) - accepted_count} not a requirement, "
        f"{len(review.waiting) - len(decisions)} still waiting"
    )


def run_checklist(arguments: argparse.Namespace) -> None:
    """Print the living checklist of a document as Markdown, or write it to --out (F-45)."""
    run_history = make_run_history(config.STORAGE)
    if run_history is None:
        # main() allows the command only with Postgres; this keeps the type honest.
        raise ChecklistError("checklist needs PRDRIFT_STORAGE=postgres: file storage keeps no runs")
    checklist = load_checklist(
        DocumentKey(name=arguments.name),
        snapshot_store=make_snapshot_store(config.STORAGE, config.DATA_DIR),
        run_history=run_history,
        tenant_id=LOCAL_TENANT_ID,
        version_number=arguments.version,
    )
    markdown = render_checklist_markdown(checklist)
    if arguments.out is None:
        print(markdown)
        return
    try:
        # newline="\n": the same file on Windows and Linux, as git keeps it.
        arguments.out.write_text(markdown + "\n", encoding="utf-8", newline="\n")
    except OSError as error:
        raise ChecklistError(f"cannot write {arguments.out}: {error.strerror}") from error
    print(f"checklist of {arguments.name} written to {arguments.out}")


def read_diff(arguments: argparse.Namespace) -> str:
    """Return the diff from --diff, or from git with --repo, --base and --head."""
    if arguments.diff is not None:
        # Same rule as local_git.py: a file in another encoding (e.g. cp1251) must not stop the
        # check; undecodable bytes become the replacement character.
        diff_path: Path = arguments.diff
        return diff_path.read_text(encoding="utf-8", errors="replace")
    return get_code_change(arguments.repo, arguments.base, arguments.head).diff


def print_check_result(check_result: CheckResult) -> None:
    """Print one line per requirement status, then the undocumented behaviour."""
    for requirement_status in check_result.statuses:
        diff_quote = requirement_status.diff_quote or "-"
        print(
            f"{requirement_status.req_id} | {requirement_status.status} | "
            f"{requirement_status.reason} | {diff_quote}"
        )
    print("Undocumented behaviour:")
    for behaviour in check_result.undocumented_behaviour:
        print(f"  - {behaviour}")
    if not check_result.undocumented_behaviour:
        print("  none")


def run_check(arguments: argparse.Namespace) -> None:
    """Check one diff against the PRD's stored requirements and print statuses and cost."""
    llm_client = make_llm_client(arguments.provider, arguments.model)
    # The diff comes first: a typo in a branch name must stop the run before any paid LLM call.
    diff = read_diff(arguments)
    # Cached: the first run extracts the requirements, later runs reuse them (0 LLM calls).
    # The extraction is not in this check's cost (see below), so its entry is not kept.
    ingest_result = ingest_prd(
        arguments.prd, llm_client, choose_document_name(arguments.prd, name=None)
    )

    # The model may have invented a requirement whose quote is not in the PRD: never checked.
    requirements, ungrounded = separate_ungrounded(
        ingest_result.requirements, ingest_result.snapshot.markdown
    )
    if ungrounded and not requirements:
        raise ValueError(
            f"nothing to check: no requirement of {arguments.prd.name} has its quote in the PRD"
        )

    # A run id of its own, so the ledger can tell what this PR check cost; extraction is not in
    # it, because one extraction serves many PRs.
    run_id = new_run_id()
    run_entries: list[LedgerEntry] = []
    check_result = check_pr(
        requirements,
        diff,
        llm_client,
        run_id=run_id,
        run_entries=run_entries,
        ledger=make_ledger(config.STORAGE, config.DATA_DIR),
    )

    # Said first, because the run cost below does not include a new extraction: it is paid once
    # per document version and stays in the ledger under its own run id.
    if ingest_result.reused_requirements:
        print("requirements: reused")
    else:
        print("requirements: new (extracted now; its cost is in the ledger, not in this run)")
    for requirement in ungrounded:
        print(f"not checked: {requirement.req_id}, {describe_missing_quote(requirement)}")
    print_check_result(check_result)

    # The entries in memory, not the ledger read back: an entry that could not be written
    # (accounting.py logged it) does not change what this check cost.
    llm_entries = choose_entries_of_kind(run_entries, "llm")
    print(
        format_run_summary(
            run_id, sum_ledger_entries(llm_entries), llm_client.provider, llm_client.model
        )
    )
    embedding_entries = choose_entries_of_kind(run_entries, "embedding")
    if embedding_entries:
        print(format_embedding_summary(embedding_entries))


def format_ledger_line(call_kind: CallKind, provider: str, model: str, totals: LedgerTotals) -> str:
    """Return one line of "prdrift ledger": calls, tokens, money and median time of one model.

    An embedding line starts with "embeddings |", so its cost is never read as an LLM cost; one
    embedding "call" there is the embeddings of one run.
    """
    median_seconds = totals.median_duration_ms / 1000
    if call_kind == "embedding":
        kind_prefix = "embeddings | "
    else:
        kind_prefix = ""
    return (
        f"{kind_prefix}{provider} | {model} | {totals.call_count} calls, "
        f"{totals.failed_call_count} failed"
        f" | {totals.input_tokens} in / {totals.output_tokens} out tokens"
        f" | {format_cost(totals.cost_usd, provider, model)} | median {median_seconds:.1f} s"
    )


def run_ledger(arguments: argparse.Namespace) -> None:
    """Print one line of totals per provider and model found in the ledger."""
    # The file or the table llm_calls, as PRDRIFT_STORAGE says; the table adds up in SQL.
    ledger = make_ledger(config.STORAGE, config.DATA_DIR)
    totals_by_model = ledger.sum_by_model(LOCAL_TENANT_ID)
    if not totals_by_model:
        print("ledger is empty")
        return
    for (call_kind, provider, model), totals in totals_by_model.items():
        print(format_ledger_line(call_kind, provider, model, totals))


def run_import_ledger(arguments: argparse.Namespace) -> None:
    """Copy the lines of data/ledger.jsonl into the table llm_calls, skipping those already there."""
    ledger_path = config.DATA_DIR / LEDGER_FILE_NAME
    if not ledger_path.is_file():
        print(f"nothing to import: {ledger_path} does not exist")
        return
    # A generator, read in batches by import_entries(): the whole file is never in memory.
    counts = PostgresLedger(connect_to_database()).import_entries(
        iterate_ledger_entries(ledger_path)
    )
    print(
        f"imported {counts.added} ledger lines from {ledger_path}; "
        f"{counts.already_stored} were in the table already, {counts.refused} refused"
    )


def run_config(arguments: argparse.Namespace) -> None:
    """Print the effective repository settings as YAML, defaults included."""
    repository_config = config.load_repository_config(arguments.file)
    # sort_keys=False keeps the order of the fields in RepositoryConfig. allow_unicode=True prints
    # a Hebrew or Cyrillic path as it is, not as \u05de codes; main() set stdout to UTF-8.
    # exclude_none: a documents entry shows only the one of "document" and "prd" it uses.
    settings_yaml = yaml.safe_dump(
        repository_config.model_dump(exclude_none=True), sort_keys=False, allow_unicode=True
    )
    print(settings_yaml, end="")


def list_alternatives(error: LLMTimeoutError) -> list[str]:
    """Return "provider (model)" for every ready provider that would call a different model.

    The same model through another provider is left out: ollama and ollama-openai both reach the
    same Ollama server, so an overloaded gemma4:cloud is overloaded on both.
    """
    return [
        f"{provider} ({DEFAULT_MODELS[provider]})"
        for provider in list_ready_providers()
        if provider != error.provider and DEFAULT_MODELS[provider] != error.model
    ]


def describe_timeout(error: LLMTimeoutError) -> str:
    """Return the timeout message with the providers the user can switch to with --provider."""
    message = error.describe_wait()
    alternatives = list_alternatives(error)
    if not alternatives:
        return message
    return f"{message} or use --provider: {', '.join(alternatives)}"


def describe_error(error: Exception) -> str:
    """Return a short message for an expected error: one line, or one line per config problem."""
    if isinstance(error, LLMTimeoutError):
        return describe_timeout(error)
    if isinstance(error, (TrackerError, MissingDoneWhenError)):
        # Already one line that names the card; the token is never in it.
        return str(error)
    if isinstance(error, (DecisionError, ChecklistError)):
        # Already one line that names the document and the id or version.
        return str(error)
    if isinstance(error, config.RepositoryConfigError):
        # Already says the file and the line or field; one line per problem, kept as it is.
        return str(error)
    if isinstance(error, TimeoutError):
        # The lock's message already names the document and the wait.
        return f"{error}; try again when that run has finished"
    if isinstance(error, OperationalError):
        # The driver's message can name the host and the user; the URL with its password is
        # never in it, but one line without details is enough to act on.
        return (
            "cannot reach the database in PRDRIFT_DATABASE_URL: "
            "is it running, and are the database name, user and password right?"
        )
    if isinstance(error, ProgrammingError):
        # The first line of the database's own message, e.g. 'relation "snapshots" does not
        # exist'. Not only a missing table raises this error, so the hint does not replace it.
        database_message = str(error.orig).splitlines()[0]
        return (
            f"database error: {database_message}; if the tables are missing, run "
            "'uv run --env-file .env alembic upgrade head'"
        )
    if isinstance(error, ValidationError):
        # pydantic's own message has one line per broken field; the count is enough here.
        return f"the model's answer does not match {error.title} ({error.error_count()} errors)"
    # Git's message can span several lines.
    return f"{type(error).__name__}: {collapse_whitespace(str(error))}"


COMMANDS = {
    "ingest": run_ingest,
    "approve": run_approve,
    "reject": run_reject,
    "checklist": run_checklist,
    "check": run_check,
    "ledger": run_ledger,
    "import-ledger": run_import_ledger,
    "config": run_config,
}


def main(argv: list[str] | None = None) -> int:
    """Parse the command line, run the subcommand and return the exit code.

    argv None means the real command line; tests pass their own list.
    """
    config.configure_logging()
    # Requirements and diffs may contain Cyrillic or Hebrew; the Windows console code page has
    # neither. A stream replaced by an IDE or a test may have no reconfigure(); it stays as it is.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    if isinstance(sys.stderr, io.TextIOWrapper):
        sys.stderr.reconfigure(encoding="utf-8")

    parser = build_parser()
    # Exits with code 2 on a wrong command line, before any work.
    arguments = parser.parse_args(argv)
    # Only ingest and check take a PRD file to check before the work starts.
    if arguments.command in ("ingest", "check"):
        check_arguments(parser, arguments)
    if arguments.command in ("approve", "reject", "checklist") and config.STORAGE != "postgres":
        parser.error(
            f"{arguments.command} needs PRDRIFT_STORAGE=postgres: file storage keeps no approvals"
        )
    if arguments.command == "import-ledger" and config.STORAGE != "postgres":
        parser.error(
            "import-ledger needs PRDRIFT_STORAGE=postgres: it copies the file ledger into the "
            "database"
        )

    try:
        COMMANDS[arguments.command](arguments)
    except EXPECTED_ERRORS as error:
        # An expected error is one line; the traceback only when a developer asks for it
        # (PRDRIFT_SHOW_TRACEBACK=1), not in every DEBUG run of the development mode.
        if config.SHOW_TRACEBACK:
            logger.warning("%s failed", arguments.command, exc_info=True)
        print(f"error: {describe_error(error)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
