"""GitHub webhook deliveries: the signature check and the whole path from an event to a PR comment.

It lives in application/, not in the FastAPI route, because the planned Lambda ingress and queue
worker will run the same code (ARCHITECTURE §4). The payload is untrusted input (CLAUDE.md rule 4):
its signature is checked before anything reads it, and the settings and the PRD are read from the
base branch, because the PR author writes the PR branch. Each run asks once for the last commit of
the base branch and reads every file at that commit: the base commit named in the PR may be older
than the branch. A PRD registered by name (ADR-0017) is not read at all: its stored requirements
are loaded by name inside the tenant.

A PR is checked only against requirements a person accepted (PRD F-04, ADR-0018): the others of
the newest version wait for "/drift approve" or "/drift reject" and are listed in the comment. File
storage keeps no decisions, so there the newest list is used and the comment says that nobody
approved it. With both, a requirement whose quote is not in the PRD is never checked: the model may
have invented it, and the comment lists it in a part of its own.

The whole run of one PR happens under the PullRequestLock (ADR-0019): a second delivery of the
same PR waits, then takes the check from the cache or checks the newer head. Before publishing,
the run reads the PR head again and publishes no result if a push came during the check; only a
decision command is still answered.

A branch named "DRIFT-41-{slug}" links the PR to Jira card DRIFT-41 when .prdrift.yml names the
project DRIFT (F-05, F-06): the "Done when" section of the card is read on every run, ingested as
the document "jira:DRIFT-41" and the PR is checked against its accepted requirements only, instead
of the documents linked by paths. Nothing is ever written to Jira.

The PR's comment is stored by id (ADR-0020): the same result updates it in place, a changed one
minimizes it as outdated and adds a new comment at the bottom of the conversation.

Every run that reaches a check writes one record when it ends (application/run_history.py): its
outcome, commits, cost, and for a published check the status of every requirement. A merged PR
is recorded too, and starts no check (ADR-0016).

A PR whose filtered diff is over MAX_DIFF_CHARACTERS is checked on retrieved code at once
(application/retrieved_code.py, ADR-0025): each requirement in its own call on the code the search
found for it. A failed code search fails the run and says so in the PR comment; there is no other
way of checking it.
"""

import hashlib
import hmac
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import cast

from prdrift.application.accounting import (
    LOCAL_TENANT_ID,
    Ledger,
    LedgerEntry,
    choose_entries_of_kind,
    new_run_id,
    sum_ledger_entries,
    summarize_embedding_costs,
)
from prdrift.application.check_cache import CheckCache, make_check_cache_key
from prdrift.application.check_pr import (
    MAX_DIFF_CHARACTERS,
    PROMPT_VERSION,
    RETRIEVED_CODE_PROMPT_VERSION,
    check_pr,
)
from prdrift.application.diff_source import DiffSource, UnusableFileError
from prdrift.application.extract_requirements import PROMPT_VERSION as EXTRACTION_PROMPT_VERSION
from prdrift.application.ingest_document import (
    IngestResult,
    SnapshotReader,
    ingest_document,
    ingest_snapshot,
)
from prdrift.application.link_pull_request import find_linked_documents, find_task_key
from prdrift.application.living_checklist import build_run_checklist
from prdrift.application.llm_client import LLMClient
from prdrift.application.publisher import Publisher, PullRequestCommentStore
from prdrift.application.pull_request_diff import (
    NothingToCheckError,
    describe_nothing_to_check,
    read_pull_request_diff,
)
from prdrift.application.pull_request_lock import PullRequestLock, PullRequestLockKey
from prdrift.application.requirement_decisions import (
    DecisionError,
    decide_from_comment,
    review_newest_version,
)
from prdrift.application.retrieved_code import CodeSearchTools, RetrievedCodeCheck
from prdrift.application.run_history import (
    DocumentCheckRecord,
    PullRequestMerge,
    RunHistory,
    RunOutcome,
    RunProgress,
    RunRecord,
    RunTrigger,
)
from prdrift.application.search_queries import CodeSearchError
from prdrift.application.snapshot_store import (
    DocumentKey,
    DocumentReviewState,
    RepositoryKey,
    SnapshotStore,
)
from prdrift.application.storage_errors import StorageWriteError
from prdrift.application.task_documents import (
    MissingDoneWhenError,
    TaskNotFoundError,
    TaskReader,
    TrackerError,
    build_task_snapshot,
    make_jira_document_name,
)
from prdrift.application.triggers import Trigger, decide_trigger, read_comment_trigger
from prdrift.application.webhook_events import IssueCommentEvent, PullRequestEvent
from prdrift.config import (
    REPOSITORY_CONFIG_FILE_NAME,
    DocumentMapping,
    RepositoryConfig,
    RepositoryConfigError,
    parse_repository_config,
)
from prdrift.domain.checklist import JudgedStatus
from prdrift.domain.checklist_markdown import render_checklist_cut_note, render_checklist_details
from prdrift.domain.grounding import separate_ungrounded
from prdrift.domain.models import (
    CheckResult,
    CodeChange,
    DocumentCheckResult,
    Requirement,
    RequirementReview,
    Snapshot,
)
from prdrift.domain.pull_request_comment import (
    SHORT_COMMIT_SHA_CHARACTERS,
    ChecklistSection,
    RetrievedCodeSummary,
    make_result_fingerprint,
    render_decision_comment,
    render_problem_comment,
    render_pull_request_comment,
)
from prdrift.domain.secret_filter import FilteredDiff, filter_diff
from prdrift.domain.status_rules import replace_model_not_in_this_pr
from prdrift.domain.unread_files import (
    UnreadFiles,
    add_dropped_files,
    find_unread_files,
    mark_not_verified,
)

logger = logging.getLogger(__name__)

SIGNATURE_PREFIX = "sha256="
# The host name stored with every repository (draft section 2.2); the only one until PRD OQ-10.
GITHUB_HOST = "github"
# A PRD read from a repository comes back as text; .docx files are binary and cannot be read so.
REPOSITORY_DOCUMENT_SUFFIX = ".md"

# Why a comment that answers a decision command shows no check; each is one sentence of ours.
NO_LINKED_PRD_REASON = (
    "The changed files of this pull request match no paths of a PRD: nothing is checked."
)
HEAD_MOVED_REASON = (
    "New commits were pushed during the check, so its result is not shown. If no check of the new "
    "commits appears, comment `/drift check`."
)
CHECK_FAILED_REASON = (
    "The check of this pull request failed on the PRDrift server, so there is no result to show. "
    "Comment `/drift check` to try again."
)
# The answer while a decision command is not carried out yet: a run that stops earlier (GitHub down,
# a broken .prdrift.yml) publishes it as it is.
COMMAND_NOT_REACHED_MESSAGE = (
    "Nothing decided: PRDrift stopped before it reached this command. Send the command again."
)
# The answer when storing a decision fails. A lost database connection does not tell whether the
# decision was stored, and sending the same command twice changes nothing.
DECISION_NOT_STORED_MESSAGE = (
    "PRDrift could not store this decision because of a server error. Send the command again."
)

# Reads (repository, path, commit) and returns the file's text, or None when the file is not there.
# A plain function type, not a port: GitHub is the only implementation (AP-3).
FileTextReader = Callable[[str, str, str], str | None]
# Stores the text of a PRD read from a repository under its repository path; returns the copy's
# path. A plain function type too: the copies stay files (draft decision D-10), one implementation.
SourceDocumentSaver = Callable[[str, str], Path]


@dataclass(frozen=True)
class WebhookStorage:
    """Where one webhook run reads and writes its data; the entry point builds it."""

    snapshot_store: SnapshotStore
    snapshot_readers: Mapping[str, SnapshotReader]
    save_source_document: SourceDocumentSaver
    # Ports with a file and a Postgres implementation each; PRDRIFT_STORAGE picks them.
    check_cache: CheckCache
    ledger: Ledger
    # Our comment of each PR, so the next run finds it by id (ADR-0020).
    pull_request_comments: PullRequestCommentStore
    # One object for the whole server process: every delivery of a PR must meet the same lock.
    pull_request_lock: PullRequestLock
    # Finished runs and merged PRs; None with file storage, which keeps no history.
    run_history: RunHistory | None
    # The search cache, embedders and chunker for a PR over the size cap (ADR-0025).
    code_search: CodeSearchTools


@dataclass(frozen=True)
class DocumentRequirements:
    """What one linked PRD gives a check: its requirements and the text version they came from."""

    document_name: str
    # Hash of the snapshot's Markdown, a part of the exact-cache key.
    content_hash: str
    requirements: list[Requirement]
    # The stored set the requirements come from; None when the store keeps no sets by id (files).
    requirement_set_id: int | None = None
    # The newest version and the decisions on it; None when the store keeps no decisions.
    version_number: int | None = None
    review: RequirementReview | None = None
    # False with file storage: the requirements are the newest list, approved by nobody.
    is_approval_kept: bool = True
    # Left out of requirements, because their quote is not in the PRD; the comment lists them.
    ungrounded: Sequence[Requirement] = ()
    # The Jira key when the document is the PR's card, for the comment's heading.
    task_key: str | None = None
    # Which stored document the requirements belong to, for its living checklist; None when the
    # store keeps no decisions.
    document_key: DocumentKey | None = None

    @property
    def has_accepted_requirements(self) -> bool:
        """Say whether a person accepted anything to check; with file storage nobody has to."""
        return self.review is None or bool(self.review.checked)


@dataclass(frozen=True)
class PlannedComment:
    """The PR comment a run is about to publish and the head commit it speaks about."""

    body: str
    # None when the comment checks no diff (only the answer to a decision command): such a
    # comment cannot be stale.
    head_sha: str | None
    # True when the comment says why nothing was checked (a broken config, a missing PRD).
    is_problem: bool = False
    # True when the run failed but still says why in the comment (a failed code search): the run
    # is recorded as failed, so its delivery can be sent again.
    is_failure: bool = False


class LinkedDocumentError(Exception):
    """A PRD named in .prdrift.yml cannot be used; the message goes into the PR comment."""


class OnlySecretStoresError(Exception):
    """Every file the PR changed is a secret store, so nothing is sent; said in the PR comment."""


def verify_github_signature(secret: str, body: bytes, header: str | None) -> bool:
    """Return True when the X-Hub-Signature-256 header is the HMAC-SHA256 of the body."""
    if header is None:
        return False
    expected_signature = (
        SIGNATURE_PREFIX + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    )
    # compare_digest takes the same time wherever the first wrong character is, so an attacker
    # cannot guess the signature one character at a time by measuring the answer time.
    # Both sides as bytes: with str it raises TypeError on a non-ASCII header.
    return hmac.compare_digest(expected_signature.encode("utf-8"), header.encode("utf-8"))


def read_pull_request_number(event: PullRequestEvent | IssueCommentEvent) -> int:
    """Return the number of the PR this event is about."""
    if isinstance(event, PullRequestEvent):
        return event.pull_request.number
    return event.issue.number


def read_repository_config(
    repository: str, base_sha: str, read_file_text: FileTextReader
) -> RepositoryConfig:
    """Return the settings at the base branch's commit; a missing file gives the defaults."""
    config_text = read_file_text(repository, REPOSITORY_CONFIG_FILE_NAME, base_sha)
    if config_text is None:
        return RepositoryConfig()
    return parse_repository_config(config_text, REPOSITORY_CONFIG_FILE_NAME)


def store_linked_document(
    repository_path: str,
    repository: str,
    base_sha: str,
    read_file_text: FileTextReader,
    save_source_document: SourceDocumentSaver,
) -> Path:
    """Read a linked PRD from the base branch, store a copy and return the copy's path."""
    if PurePosixPath(repository_path).suffix.lower() != REPOSITORY_DOCUMENT_SUFFIX:
        raise LinkedDocumentError(
            f"{repository_path}: only Markdown PRDs ({REPOSITORY_DOCUMENT_SUFFIX}) can be read "
            "from the repository"
        )
    document_text = read_file_text(repository, repository_path, base_sha)
    if document_text is None:
        raise LinkedDocumentError(
            f"{repository_path}: not found in the base branch at commit "
            f"{base_sha[:SHORT_COMMIT_SHA_CHARACTERS]}; a PRD is read from the base branch, so it "
            "must be merged there first"
        )
    # Before the paid extraction: there is nothing to extract from an empty file.
    if not document_text.strip():
        raise LinkedDocumentError(f"{repository_path}: the file is empty")
    return save_source_document(document_text, repository_path)


def store_linked_documents(
    linked_documents: list[DocumentMapping],
    repository: str,
    base_sha: str,
    read_file_text: FileTextReader,
    save_source_document: SourceDocumentSaver,
) -> dict[str, Path]:
    """Read every prd: file from the base branch, store a copy and return the copy paths by file.

    Raises LinkedDocumentError or UnusableFileError for the first file that cannot be used. It
    runs before any LLM call, like load_registered_documents(): a bad second file must not come
    after paid work on the first one that the problem comment then throws away.
    """
    stored_paths = {}
    for document in linked_documents:
        if document.prd is None:
            continue
        stored_paths[document.prd] = store_linked_document(
            document.prd, repository, base_sha, read_file_text, save_source_document
        )
    return stored_paths


def load_registered_documents(
    linked_documents: list[DocumentMapping], snapshot_store: SnapshotStore, tenant_id: str
) -> dict[str, DocumentReviewState]:
    """Return the newest set and the decisions of every registered document the entries name.

    Raises LinkedDocumentError for a name nobody registered. It runs before any LLM call, so a
    typo in a name costs nothing and no half-checked PR is shown (ADR-0017).
    """
    registered_documents = {}
    for document in linked_documents:
        if document.document is None:
            continue
        # The tenant comes from the repository, never from the config: a name in one client's
        # config can never reach another client's document (NFR-8).
        review_state = snapshot_store.load_document_review(
            tenant_id, DocumentKey(name=document.document)
        )
        if review_state is None:
            raise LinkedDocumentError(
                f"document {document.document!r}: no document is registered under this name; "
                f"register it with 'prdrift ingest {{file}} --name {document.document}' "
                "(registered documents need PRDRIFT_STORAGE=postgres on the PRDrift server)"
            )
        registered_documents[document.document] = review_state
    return registered_documents


# Said after a stored decision when Jira could not give the PR's card (a timeout, Jira down).
JIRA_UNAVAILABLE_PROBLEM = (
    "the Jira card of this branch could not be read (Jira did not answer), so the check did not "
    "run; write '/drift check' again later"
)


@dataclass(frozen=True)
class LinkedTask:
    """The Jira card a PR's branch links to, read before any LLM call."""

    key: str
    # The "Done when" section of the card.
    snapshot: Snapshot


def load_linked_task(task_key: str, read_tracker_task: TaskReader | None) -> LinkedTask:
    """Read the PR's Jira card and return it with the snapshot of its "Done when" section.

    Raises LinkedDocumentError when this server has no Jira login, TaskNotFoundError when Jira has
    no such card, another TrackerError when Jira cannot answer, and MissingDoneWhenError when the
    card has no "Done when" section. It runs before any LLM call, like load_registered_documents().
    """
    if read_tracker_task is None:
        raise LinkedDocumentError(
            f"the branch links Jira card {task_key}, but this PRDrift server has no Jira login "
            "(PRDRIFT_JIRA_BASE_URL, PRDRIFT_JIRA_EMAIL, PRDRIFT_JIRA_API_TOKEN)"
        )
    task = read_tracker_task(task_key)
    return LinkedTask(key=task_key, snapshot=build_task_snapshot(task))


def choose_requirements_for_check(
    document: DocumentKey, review_state: DocumentReviewState, keeps_approvals: bool
) -> DocumentRequirements:
    """Return the accepted requirements of the newest version for the check (F-04, ADR-0018)."""
    document_name = document.name
    newest = review_state.newest
    if not keeps_approvals:
        return choose_unapproved_requirements(document_name, newest.snapshot, newest.requirements)
    review = review_newest_version(review_state)
    # Only what a person accepted: no requirement gets a status from an AI extraction that no
    # person has read (R-2). The waiting ones are listed in the comment instead.
    return DocumentRequirements(
        document_name=document_name,
        content_hash=newest.snapshot.content_hash,
        requirements=review.checked,
        requirement_set_id=newest.set_id,
        version_number=newest.version_number,
        review=review,
        ungrounded=review.ungrounded,
        document_key=document,
    )


def choose_unapproved_requirements(
    document_name: str, snapshot: Snapshot, requirements: list[Requirement]
) -> DocumentRequirements:
    """Return what to check when the store keeps no decisions: every one with its quote in the PRD."""
    grounded, ungrounded = separate_ungrounded(requirements, snapshot.markdown)
    return DocumentRequirements(
        document_name=document_name,
        content_hash=snapshot.content_hash,
        requirements=grounded,
        ungrounded=ungrounded,
        is_approval_kept=False,
    )


def ingest_repository_document(
    *,
    repository_path: str,
    source_path: Path,
    repository: RepositoryKey,
    llm_client: LLMClient,
    storage: WebhookStorage,
    tenant_id: str,
    run_id: str,
    progress: RunProgress,
) -> DocumentRequirements:
    """Ingest the stored copy of a prd: file as a document of this repository.

    The ingest runs even when requirements are accepted: a changed file must become a new
    version that someone can decide on, and an unchanged one costs no LLM call. Its LLM call, if
    any, adds a ledger entry to progress.ledger_entries.
    """
    document = DocumentKey(name=repository_path, repository=repository)
    ingest_result = ingest_document(
        source_path,
        llm_client,
        prompt_version=EXTRACTION_PROMPT_VERSION,
        run_id=run_id,
        ledger=storage.ledger,
        # Named by its path inside the repository: docs/a/pricing.md and docs/b/pricing.md, or
        # the same path in two repositories, are different documents.
        document=document,
        snapshot_store=storage.snapshot_store,
        snapshot_readers=storage.snapshot_readers,
        tenant_id=tenant_id,
        # The ledger entries of this run, in memory, for the cost in the footer.
        run_entries=progress.ledger_entries,
        # The same lock object as the PR's, keyed by the document: two PRs that link one prd: file
        # extract it once. The PR lock stays held meanwhile; a run holds at most one document at a
        # time, so two runs never wait for each other in a circle.
        ingest_lock=storage.pull_request_lock,
    )
    return choose_ingested_requirements(
        repository_path, document, ingest_result, storage.snapshot_store, tenant_id
    )


def ingest_task_document(
    *,
    linked_task: LinkedTask,
    llm_client: LLMClient,
    storage: WebhookStorage,
    tenant_id: str,
    run_id: str,
    progress: RunProgress,
) -> DocumentRequirements:
    """Ingest the PR's Jira card as the document "jira:{key}" and return what to check.

    The same document as "prdrift ingest --jira": a card changed since the last run becomes a
    new version, and the decisions carry over by the quote of each requirement (ADR-0018).
    """
    document_name = make_jira_document_name(linked_task.key)
    # Named without a repository, like a registered document: a card belongs to the tenant, and
    # "prdrift approve jira:{key}" on the command line finds the same versions.
    document = DocumentKey(name=document_name)
    ingest_result = ingest_snapshot(
        linked_task.snapshot,
        llm_client,
        prompt_version=EXTRACTION_PROMPT_VERSION,
        run_id=run_id,
        ledger=storage.ledger,
        document=document,
        snapshot_store=storage.snapshot_store,
        tenant_id=tenant_id,
        run_entries=progress.ledger_entries,
        ingest_lock=storage.pull_request_lock,
    )
    document_requirements = choose_ingested_requirements(
        document_name, document, ingest_result, storage.snapshot_store, tenant_id
    )
    return replace(document_requirements, task_key=linked_task.key)


def choose_ingested_requirements(
    document_name: str,
    document: DocumentKey,
    ingest_result: IngestResult,
    snapshot_store: SnapshotStore,
    tenant_id: str,
) -> DocumentRequirements:
    """Return what to check after an ingest: the accepted requirements, or on files the newest."""
    if not snapshot_store.keeps_approvals:
        return choose_unapproved_requirements(
            document_name, ingest_result.snapshot, ingest_result.requirements
        )
    review_state = snapshot_store.load_document_review(tenant_id, document)
    if review_state is None:
        # The ingest has just stored a set, so this means the store lost it.
        raise LookupError(f"{document_name}: the requirement list just stored is not found")
    return choose_requirements_for_check(document, review_state, keeps_approvals=True)


# What a run checks: the whole filtered diff, or the code retrieved per requirement for a PR over
# the size cap (ADR-0025).
CodeToCheck = FilteredDiff | RetrievedCodeCheck


def check_document(
    *,
    document_requirements: DocumentRequirements,
    code_to_check: CodeToCheck,
    llm_client: LLMClient,
    storage: WebhookStorage,
    tenant_id: str,
    check_prompt_version: str,
    run_id: str,
    progress: RunProgress,
    unread_files: UnreadFiles,
) -> DocumentCheckResult:
    """Check the PR against one PRD's requirements, or take the same check from the exact cache.

    Every LLM call made here adds its ledger entry to progress.ledger_entries; a cached step adds
    none. A check against a stored set adds a record to progress.document_checks for the history.
    A MISSING becomes NOT_VERIFIED when unread_files may hold the requirement (ADR-0015); this is
    done after the cache, so a cached result stays what the model and the gate said.
    """
    document_name = document_requirements.document_name
    requirements = document_requirements.requirements
    if not document_requirements.has_accepted_requirements:
        logger.info("run %s: %s has no accepted requirements: no check", run_id, document_name)
        return make_document_check_result(document_requirements, check_result=None)
    # Only file storage comes here: with decisions, the case above has returned already.
    if not requirements and document_requirements.ungrounded:
        logger.info(
            "run %s: no requirement of %s has its quote in the PRD: no check", run_id, document_name
        )
        return make_document_check_result(document_requirements, check_result=None)
    # A check with no requirements would pay for the whole diff and could report nothing.
    if not requirements:
        logger.info("run %s: %s has no requirements: no check", run_id, document_name)
        empty_result = CheckResult(statuses=[], undocumented_behaviour=[])
        return make_document_check_result(document_requirements, check_result=empty_result)

    code_selection = None
    if isinstance(code_to_check, RetrievedCodeCheck):
        retrieved_result = code_to_check.check_requirements(
            requirements, document_requirements.content_hash, storage.check_cache
        )
        check_result = retrieved_result.check_result
        cache_key = retrieved_result.cache_key
        is_from_cache = retrieved_result.from_cache
        code_selection = retrieved_result.code_selection
        # Read at the head commit, a kept file can still be unreadable (too large, not UTF-8):
        # a requirement not found may sit there just as in a file the noise filter left out.
        unread_files = add_dropped_files(unread_files, code_to_check.unread_files)
    else:
        check_result, cache_key, is_from_cache = check_whole_diff(
            document_requirements=document_requirements,
            filtered_diff=code_to_check,
            llm_client=llm_client,
            storage=storage,
            tenant_id=tenant_id,
            check_prompt_version=check_prompt_version,
            run_id=run_id,
            progress=progress,
        )
    check_result = mark_not_verified(check_result, unread_files, requirements)

    # File storage has no set ids, and it keeps no history either.
    if document_requirements.requirement_set_id is not None:
        progress.add_document_check(
            DocumentCheckRecord(
                requirement_set_id=document_requirements.requirement_set_id,
                cache_key=cache_key,
                from_cache=is_from_cache,
                check_result=check_result,
                code_selection=code_selection,
            )
        )
    return make_document_check_result(
        document_requirements,
        check_result=check_result,
        is_checked_on_retrieved_code=isinstance(code_to_check, RetrievedCodeCheck),
    )


def check_whole_diff(
    *,
    document_requirements: DocumentRequirements,
    filtered_diff: FilteredDiff,
    llm_client: LLMClient,
    storage: WebhookStorage,
    tenant_id: str,
    check_prompt_version: str,
    run_id: str,
    progress: RunProgress,
) -> tuple[CheckResult, str, bool]:
    """Check the whole diff in one call, or take it from the cache; return it, its key, cached."""
    requirements = document_requirements.requirements
    cache_key = make_check_cache_key(
        tenant_id=tenant_id,
        content_hash=document_requirements.content_hash,
        requirements=requirements,
        diff=filtered_diff.text,
        extraction_prompt_version=EXTRACTION_PROMPT_VERSION,
        check_prompt_version=check_prompt_version,
        provider=llm_client.provider,
        model=llm_client.model,
    )
    check_result = storage.check_cache.load_check_result(tenant_id, cache_key)
    if check_result is not None:
        logger.info(
            "run %s: %s taken from the check cache: 0 LLM calls",
            run_id,
            document_requirements.document_name,
        )
        # A defence: the key holds the check prompt version, so entries saved with prompt v2
        # (which offered NOT_IN_THIS_PR) are no longer found, but no cached NOT_IN_THIS_PR from
        # a model may reach the comment. The rule changes nothing in a newer entry.
        return replace_model_not_in_this_pr(check_result), cache_key.cache_key, True
    check_result = check_pr(
        requirements,
        filtered_diff.text,
        llm_client,
        prompt_version=check_prompt_version,
        run_id=run_id,
        run_entries=progress.ledger_entries,
        ledger=storage.ledger,
    )
    try:
        storage.check_cache.save_check_result(tenant_id, cache_key, check_result)
    except StorageWriteError:
        # The check is already paid: a full disk or a lost database connection must not lose
        # its comment. The next run on this diff only pays once more.
        logger.warning("run %s: could not save the check cache entry", run_id, exc_info=True)
    return check_result, cache_key.cache_key, False


def make_document_check_result(
    document_requirements: DocumentRequirements,
    check_result: CheckResult | None,
    is_checked_on_retrieved_code: bool = False,
) -> DocumentCheckResult:
    """Return the comment section data of one PRD: the check and what its approval says."""
    return DocumentCheckResult(
        document_name=document_requirements.document_name,
        check_result=check_result,
        version_number=document_requirements.version_number,
        review=document_requirements.review,
        is_approval_kept=document_requirements.is_approval_kept,
        ungrounded=list(document_requirements.ungrounded),
        task_key=document_requirements.task_key,
        is_checked_on_retrieved_code=is_checked_on_retrieved_code,
    )


def compute_run_cost(run_entries: list[LedgerEntry]) -> float | None:
    """Return what the entries cost in USD; None for a free provider or a call without token counts.

    Given all of a run's entries, it is what the run cost, embeddings included (the stored run).
    Given only its LLM calls, it is the LLM part the PR comment footer shows next to the model.
    """
    # A run that took everything from the caches made no call, and that means $0, not "unknown".
    if not run_entries:
        return 0.0
    # The entries in memory, not the ledger file read back: a ledger line that could not be
    # written must not make the run look cheaper.
    return sum_ledger_entries(run_entries).cost_usd


def build_checks_comment(
    *,
    code_change: CodeChange,
    linked_documents: list[DocumentMapping],
    repository: RepositoryKey,
    base_sha: str,
    read_file_text: FileTextReader,
    llm_client: LLMClient,
    storage: WebhookStorage,
    tenant_id: str,
    check_prompt_version: str,
    run_id: str,
    progress: RunProgress,
    pull_request_number: int,
    code_to_check: CodeToCheck,
    unread_files: UnreadFiles,
    decision_message: str | None = None,
    task_key: str | None = None,
    read_tracker_task: TaskReader | None = None,
    skipped_document_names: Sequence[str] = (),
) -> str:
    """Check the PR against its card and every linked PRD; one comment, a section each.

    code_to_check is the PR's diff after the secret filter, the only diff text that is checked,
    cached by key and counted in the comment; or, for a PR over the size cap, the check on
    retrieved code. unread_files are the changed files the noise filter
    left out that may hold a requirement: a requirement not found gets NOT_VERIFIED, not MISSING.
    skipped_document_names are the documents linked by paths that the card replaced; the comment
    names them, so a reviewer sees what this PR was not checked against.
    """
    # The card, all registered names and all prd: files first: a bad one must stop the run before
    # any paid call.
    linked_task = None
    if task_key is not None:
        linked_task = load_linked_task(task_key, read_tracker_task)
    registered_documents = load_registered_documents(
        linked_documents, storage.snapshot_store, tenant_id
    )
    stored_paths = store_linked_documents(
        linked_documents,
        repository.full_name,
        base_sha,
        read_file_text,
        storage.save_source_document,
    )
    documents_to_check = []
    if linked_task is not None:
        documents_to_check.append(
            ingest_task_document(
                linked_task=linked_task,
                llm_client=llm_client,
                storage=storage,
                tenant_id=tenant_id,
                run_id=run_id,
                progress=progress,
            )
        )
    for document in linked_documents:
        if document.document is not None:
            document_requirements = choose_requirements_for_check(
                DocumentKey(name=document.document),
                registered_documents[document.document],
                keeps_approvals=storage.snapshot_store.keeps_approvals,
            )
        elif document.prd is not None:
            document_requirements = ingest_repository_document(
                repository_path=document.prd,
                source_path=stored_paths[document.prd],
                repository=repository,
                llm_client=llm_client,
                storage=storage,
                tenant_id=tenant_id,
                run_id=run_id,
                progress=progress,
            )
        else:
            # Unreachable: DocumentMapping refuses a mapping without document and prd.
            raise ValueError(f"mapping for {document.paths} names no PRD")
        documents_to_check.append(document_requirements)
    document_checks = [
        check_document(
            document_requirements=document_requirements,
            code_to_check=code_to_check,
            llm_client=llm_client,
            storage=storage,
            tenant_id=tenant_id,
            check_prompt_version=check_prompt_version,
            run_id=run_id,
            progress=progress,
            unread_files=unread_files,
        )
        for document_requirements in documents_to_check
    ]
    checklist_sections = build_checklist_sections(
        documents_to_check,
        document_checks,
        run_history=storage.run_history,
        tenant_id=tenant_id,
        run_id=run_id,
        repository=repository,
        pull_request_number=pull_request_number,
    )
    retrieved_code_summary = None
    if isinstance(code_to_check, RetrievedCodeCheck):
        # The search embedders write their ledger entries when they close, and the footer must
        # show their cost: so they close here, before the comment is rendered.
        code_to_check.close()
        progress.masked_secret_counts = code_to_check.masked_secret_counts
        masked_secret_count = sum(code_to_check.masked_secret_counts.values())
        secret_store_paths = code_to_check.secret_store_paths
        retrieved_code_summary = summarize_retrieved_code_check(
            code_to_check, diff_characters=len(code_change.diff)
        )
    else:
        masked_secret_count = code_to_check.masked_total
        secret_store_paths = list(code_to_check.secret_store_paths)
    return render_pull_request_comment(
        document_checks,
        head_sha=code_change.head_sha,
        run_id=run_id,
        provider=llm_client.provider,
        model=llm_client.model,
        # The LLM calls only: the footer names the LLM's provider and model next to this cost,
        # so "free provider" must not turn into "$0.0000" because of a local embedder.
        cost_usd=compute_run_cost(choose_entries_of_kind(progress.ledger_entries, "llm")),
        embedding_costs=summarize_embedding_costs(progress.ledger_entries),
        decision_message=decision_message,
        task_key=task_key,
        skipped_document_names=skipped_document_names,
        checklist_sections=checklist_sections,
        masked_secret_count=masked_secret_count,
        secret_store_paths=secret_store_paths,
        retrieved_code_summary=retrieved_code_summary,
    )


def summarize_retrieved_code_check(
    retrieved_code_check: RetrievedCodeCheck, diff_characters: int
) -> RetrievedCodeSummary | None:
    """Return what the comment says about a check on retrieved code; None when nothing was searched.

    No search happens when no document had an accepted requirement: then the comment has no
    requirement checked on retrieved code to speak of.
    """
    search_model = retrieved_code_check.search_model
    if search_model is None:
        return None
    return RetrievedCodeSummary(
        diff_characters=diff_characters,
        max_diff_characters=MAX_DIFF_CHARACTERS,
        chunks_per_requirement=retrieved_code_check.tools.chunks_per_requirement,
        search_model=search_model,
        made_call_count=retrieved_code_check.made_call_count,
        cached_answer_count=retrieved_code_check.cached_answer_count,
    )


def build_checklist_sections(
    documents_to_check: Sequence[DocumentRequirements],
    document_checks: Sequence[DocumentCheckResult],
    *,
    run_history: RunHistory | None,
    tenant_id: str,
    run_id: str,
    repository: RepositoryKey,
    pull_request_number: int,
) -> list[ChecklistSection]:
    """Return the living checklist of every checked document that has an approved list (F-45).

    The statuses of this run are added from memory: the run is stored only after its comment is
    published, and the comment must already show this run. A document named twice in the config
    gets one section.
    """
    if run_history is None:
        # File storage keeps no history and no approvals: there is no checklist to show.
        return []
    # One time for every status of this run: they all come from the same check.
    finished_at = datetime.now(UTC)
    sections = []
    seen_documents: set[DocumentKey] = set()
    for document_requirements, document_check in zip(
        documents_to_check, document_checks, strict=True
    ):
        document = document_requirements.document_key
        review = document_requirements.review
        version_number = document_requirements.version_number
        if document is None or review is None or version_number is None:
            continue
        if document in seen_documents:
            continue
        seen_documents.add(document)
        this_run_statuses = []
        if document_check.check_result is not None:
            # The PR is open while it is checked: a merged PR starts no check (ADR-0016).
            this_run_statuses = [
                JudgedStatus(
                    status=requirement_status,
                    repository=repository.identity,
                    pull_request_number=pull_request_number,
                    is_merged=False,
                    run_id=run_id,
                    finished_at=finished_at,
                )
                for requirement_status in document_check.check_result.statuses
            ]
        try:
            checklist = build_run_checklist(
                document, version_number, review, run_history, tenant_id, this_run_statuses
            )
        # Exception on purpose: the checklist is an extra view, and this run's check is already
        # paid. A database error or a bug in the read must not take the comment away; the port
        # names no error type of its own, and application/ cannot name SQLAlchemy's.
        except Exception:
            logger.warning(
                "run %s: the checklist of %s could not be built; the comment goes without it",
                run_id,
                document.name,
                exc_info=True,
            )
            continue
        if checklist is None:
            continue
        # "prdrift checklist" finds documents registered by name only, not a prd: file.
        command_name = None
        if document.repository is None:
            command_name = document.name
        sections.append(
            ChecklistSection(
                markdown=render_checklist_details(checklist),
                cut_note=render_checklist_cut_note(checklist, command_name),
            )
        )
    return sections


def name_document_mapping(document: DocumentMapping) -> str:
    """Return the name a .prdrift.yml entry is shown under: its registered name or its file."""
    if document.document is not None:
        return document.document
    else:
        # DocumentMapping guarantees that prd is set when document is not.
        return cast(str, document.prd)


def build_comment_for_event(
    event: PullRequestEvent | IssueCommentEvent,
    diff_source: DiffSource,
    read_file_text: FileTextReader,
    llm_client: LLMClient,
    storage: WebhookStorage,
    check_prompt_version: str,
    run_id: str,
    progress: RunProgress,
    read_tracker_task: TaskReader | None = None,
) -> PlannedComment | None:
    """Return the PR comment for this event, or None when it must publish nothing.

    What the run learns on the way (commits, diff size, LLM calls, checks) goes into progress.
    read_tracker_task reads the PR's Jira card; None when this server has no Jira login.
    """
    # The default settings have every switch on, so this asks only what needs no file from GitHub:
    # a draft, or a comment from a stranger, stops here even if the repository's config is broken.
    requested_trigger = decide_trigger(event, RepositoryConfig())
    if requested_trigger is None:
        return None
    if requested_trigger is Trigger.DECISION_COMMAND:
        # Replaced by the real answer as soon as the command is carried out.
        progress.decision_message = COMMAND_NOT_REACHED_MESSAGE

    repository = event.repository.full_name
    repository_key = RepositoryKey(
        host=GITHUB_HOST, external_id=event.repository.id, full_name=repository
    )
    # One tenant for every repository until GitHub App installations are mapped to tenants.
    tenant_id = LOCAL_TENANT_ID
    number = read_pull_request_number(event)
    # Set before the try: a problem comment must name the head it was found on (None: no commit
    # read yet).
    checked_head_sha: str | None = None
    head_ref: str | None = None
    try:
        if isinstance(event, PullRequestEvent):
            base_branch = event.pull_request.base.ref
            checked_head_sha = event.pull_request.head.sha
        else:
            # An issue_comment payload names no commits: only the PR itself can tell them. Only
            # the refs, not the diff: how the diff is read depends on the config (ADR-0015).
            refs = diff_source.get_pull_request_refs(repository, number)
            base_branch = refs.base_ref
            checked_head_sha = refs.head_sha
            head_ref = refs.head_ref
        progress.head_sha = checked_head_sha
        # Asked once: the config and every PRD of this run come from one commit, also when the
        # base branch moves during the run. An error here fails the run: checking against an
        # older commit instead would show a result for old requirements without saying so.
        base_sha = diff_source.get_branch_head_sha(repository, base_branch)
        progress.base_sha = base_sha

        repository_config = read_repository_config(repository, base_sha, read_file_text)
        # Asked again with the real settings: the repository may have switched this trigger off.
        trigger = decide_trigger(event, repository_config)
        if trigger is None:
            return None
        # The card key of the branch, read once per run. Without "jira:" in the config it is
        # always None, and Jira is never called. A comment event has read the PR already, so its
        # branch tells now whether "jira:{key}" may be decided; a PR event reads the PR below.
        task_key = None
        if head_ref is not None:
            task_key = find_task_key(repository_config, head_ref)
        # Before the check, so the check that follows already uses the new decisions.
        if trigger is Trigger.DECISION_COMMAND and isinstance(event, IssueCommentEvent):
            task_document_name = None
            if task_key is not None:
                task_document_name = make_jira_document_name(task_key)
            try:
                progress.decision_message = decide_from_comment(
                    event,
                    repository_config,
                    repository_key,
                    storage.snapshot_store,
                    tenant_id,
                    run_id,
                    task_document_name=task_document_name,
                )
            except DecisionError as error:
                # A typo in a command is said on top of the check, never instead of it: the
                # check the PR already shows must not disappear (review of DRIFT-15).
                progress.decision_message = f"Nothing decided: {error}"
            except Exception:
                # The run fails, but the person must not believe that the command worked.
                progress.decision_message = DECISION_NOT_STORED_MESSAGE
                raise
        if not repository_config.documents and repository_config.jira is None:
            logger.info("run %s: %s#%d: no documents in the config", run_id, repository, number)
            if progress.decision_message is not None:
                # The answer to a command checks no diff, so a new head cannot make it stale.
                return PlannedComment(
                    body=render_decision_comment(
                        progress.decision_message, run_id, NO_LINKED_PRD_REASON
                    ),
                    head_sha=None,
                )
            return None

        # Already filtered: ignored_paths and the noise filter dropped their files (ADR-0015).
        pull_request_diff = read_pull_request_diff(
            diff_source, repository, number, repository_config.ignored_paths
        )
        code_change = pull_request_diff.code_change
        progress.note_code_change(code_change)
        checked_head_sha = code_change.head_sha
        task_key = find_task_key(repository_config, code_change.head_ref)
        linked_documents = find_linked_documents(repository_config, code_change.changed_files)
        skipped_document_names: list[str] = []
        if task_key is not None:
            # The card is this PR's task, so the PR is checked against the card only: the
            # documents linked by paths (such as "current-task") are the fallback for a branch
            # without a key. The comment names them: the branch name is written by the PR author
            # (R-17), and a key must not switch a PRD check off without a word.
            logger.info(
                "run %s: %s#%d: the branch links Jira card %s", run_id, repository, number, task_key
            )
            skipped_document_names = [
                name_document_mapping(document) for document in linked_documents
            ]
            linked_documents = []
        if task_key is None and not linked_documents:
            logger.info("run %s: %s#%d: no linked document", run_id, repository, number)
            # The person who decided still gets an answer, though this PR is checked against
            # no PRD.
            if progress.decision_message is not None:
                # The answer to a command checks no diff, so a new head cannot make it stale.
                return PlannedComment(
                    body=render_decision_comment(
                        progress.decision_message, run_id, NO_LINKED_PRD_REASON
                    ),
                    head_sha=None,
                )
            return None

        # Both checks below come after the linking, so a PR that no PRD covers stays silent.
        kept_files = pull_request_diff.filtered_files.kept_files
        if not kept_files:
            raise NothingToCheckError(describe_nothing_to_check(pull_request_diff.filtered_files))
        # Measured on the noise-filtered diff, so a large PR whose code part fits is checked whole.
        # Before the secret filter, so that its regular expressions never read more than the
        # limit: a larger PR is read file by file at its head commit instead (ADR-0025).
        diff_characters = len(code_change.diff)
        code_to_check: CodeToCheck
        if diff_characters > MAX_DIFF_CHARACTERS:
            logger.info(
                "run %s: %s#%d: the diff has %d characters, over %d: checked on retrieved code",
                run_id,
                repository,
                number,
                diff_characters,
                MAX_DIFF_CHARACTERS,
            )
            code_to_check = RetrievedCodeCheck(
                tools=storage.code_search,
                changed_files=kept_files,
                read_head_file=make_head_file_reader(
                    read_file_text, repository, code_change.head_sha
                ),
                llm_client=llm_client,
                tenant_id=tenant_id,
                run_id=run_id,
                ledger=storage.ledger,
                run_entries=progress.ledger_entries,
            )
            secret_store_paths = code_to_check.secret_store_paths
            has_files_to_send = len(secret_store_paths) < len(kept_files)
        else:
            # Once per run and before any LLM call (PRD NFR-6): from here on only the filtered
            # diff is used, so the exact-cache key, the prompt and the comment never need the raw
            # one.
            code_to_check = filter_diff(code_change.diff)
            progress.note_secret_filter(code_to_check)
            secret_store_paths = list(code_to_check.secret_store_paths)
            has_files_to_send = code_to_check.kept_file_count > 0
        if not has_files_to_send and secret_store_paths:
            raise OnlySecretStoresError(
                "every file this pull request changed is a secret store ("
                + ", ".join(secret_store_paths)
                + "): such files are never sent for analysis, so nothing is checked"
            )
        if isinstance(code_to_check, RetrievedCodeCheck):
            # Only now: a run stopped above checked nothing, so it used no check prompt at all.
            progress.check_prompt_version = RETRIEVED_CODE_PROMPT_VERSION

        try:
            checks_comment = build_checks_comment(
                code_change=code_change,
                linked_documents=linked_documents,
                repository=repository_key,
                base_sha=base_sha,
                read_file_text=read_file_text,
                llm_client=llm_client,
                storage=storage,
                tenant_id=tenant_id,
                check_prompt_version=check_prompt_version,
                run_id=run_id,
                progress=progress,
                pull_request_number=number,
                code_to_check=code_to_check,
                unread_files=find_unread_files(pull_request_diff.filtered_files),
                decision_message=progress.decision_message,
                task_key=task_key,
                read_tracker_task=read_tracker_task,
                skipped_document_names=skipped_document_names,
            )
        finally:
            # After an error too: the embeddings already made are in the ledger, and the
            # embedders' connections are closed. A second close() does nothing.
            if isinstance(code_to_check, RetrievedCodeCheck):
                code_to_check.close()
        return PlannedComment(body=checks_comment, head_sha=code_change.head_sha)
    except CodeSearchError as error:
        # The search service failed (Cloudflare down or its daily allowance used up, Voyage
        # refusing, the rewrite call): the run fails, but the PR says so in one line, with the
        # way to try again. There is no other way of checking a PR this large (ADR-0025).
        # The full text, with the provider's own words, goes to the log only: it may name the
        # account, and everybody can read a comment in a public repository.
        logger.warning(
            "run %s: %s#%d: code search failed: %s",
            run_id,
            repository,
            number,
            error,
            exc_info=True,
        )
        progress.error_type = type(error).__name__
        problem = (
            f"this pull request is over the size limit for one check, and the code search for "
            f"it failed: {error.public_reason}. Nothing was checked; comment /drift check to try again."
        )
        return PlannedComment(
            body=render_problem_comment(problem, run_id, progress.decision_message),
            head_sha=checked_head_sha,
            is_problem=True,
            is_failure=True,
        )
    # Problems that people in the repository can fix or need to know: said in the PR, no check.
    # Only these code host errors: a wrong token or GitHub being down is not the PR's fault, so
    # it stays in the log (process_pull_request_event()).
    except (
        RepositoryConfigError,
        LinkedDocumentError,
        UnusableFileError,
        NothingToCheckError,
        OnlySecretStoresError,
        # The card of the branch is not found or has no "Done when" section: the PR's author can
        # fix the key or the card. Any other TrackerError (a rejected login, a timeout, Jira down)
        # is the server's problem, like GitHub being down: it goes to the log, the run is "failed"
        # and the delivery can be sent again, while the PR keeps its last good comment.
        TaskNotFoundError,
        MissingDoneWhenError,
    ) as error:
        logger.info("run %s: %s#%d: check not run: %s", run_id, repository, number, error)
        return PlannedComment(
            body=render_problem_comment(str(error), run_id, progress.decision_message),
            head_sha=checked_head_sha,
            is_problem=True,
        )
    except TrackerError:
        # Jira could not answer: the server's problem, so the run fails and the PR keeps its last
        # comment. Only a decision command stored in this run gets an answer, or the person who
        # wrote it would never learn that it counts. Our own text, not Jira's: that may name the
        # site address, which readers of the PR do not need.
        if progress.decision_message is None:
            raise
        logger.exception(
            "run %s: %s#%d: Jira did not give the card; only the decision is answered",
            run_id,
            repository,
            number,
        )
        return PlannedComment(
            body=render_problem_comment(
                JIRA_UNAVAILABLE_PROBLEM, run_id, progress.decision_message
            ),
            head_sha=checked_head_sha,
            is_problem=True,
        )


def make_head_file_reader(
    read_file_text: FileTextReader, repository: str, head_sha: str
) -> Callable[[str], str | None]:
    """Return a reader of the PR's files at its head commit, for chunking a PR over the size cap."""

    def read_head_file(path: str) -> str | None:
        """Return the file's text at the head commit, or None when it is not there."""
        return read_file_text(repository, path, head_sha)

    return read_head_file


def has_head_moved(
    planned_comment: PlannedComment, diff_source: DiffSource, repository: str, number: int
) -> bool:
    """Say whether the PR got a new head while the run worked, so its comment would be stale."""
    if planned_comment.head_sha is None:
        return False
    current_head_sha = diff_source.get_pull_request_head_sha(repository, number)
    return current_head_sha != planned_comment.head_sha


def publish_planned_comment(
    planned_comment: PlannedComment,
    publisher: Publisher,
    comment_store: PullRequestCommentStore,
    event: PullRequestEvent | IssueCommentEvent,
    run_id: str,
) -> None:
    """Publish the comment through the stored comment of the PR, then store the one it is now in.

    The publisher updates the stored comment by its id, or minimizes it and adds a new one at the
    bottom when the result changed (ADR-0020). Called under the PR's lock: two runs never read
    the same stored comment and each add a new one.
    """
    repository_key = RepositoryKey(
        host=GITHUB_HOST, external_id=event.repository.id, full_name=event.repository.full_name
    )
    # One tenant for every repository until GitHub App installations are mapped to tenants.
    tenant_id = LOCAL_TENANT_ID
    number = read_pull_request_number(event)
    try:
        stored_comment = comment_store.load_comment(tenant_id, repository_key, number)
    # Exception on purpose: the port names no read error, and application/ cannot name
    # SQLAlchemy's. The comment needs only GitHub: without the stored id the publisher searches for
    # our newest comment, as on a PR that has none stored.
    except Exception:
        logger.warning(
            "run %s: %s#%d: could not load the stored comment; searching for ours on the PR",
            run_id,
            repository_key.full_name,
            number,
            exc_info=True,
        )
        stored_comment = None
    published_comment = publisher.publish_pull_request_comment(
        repository_key.full_name,
        number,
        planned_comment.body,
        result_fingerprint=make_result_fingerprint(planned_comment.body),
        stored_comment=stored_comment,
    )
    try:
        comment_store.save_comment(tenant_id, repository_key, number, published_comment)
    except StorageWriteError:
        # The comment is already on GitHub, so the run does not fail. With no row at all, the
        # next run searches for our newest comment and finds this one. With an older row, the
        # next changed result minimizes that older comment and leaves this one visible: a rare
        # second comment, only after a lost database write (ADR-0020).
        logger.warning(
            "run %s: %s#%d: could not store comment %d",
            run_id,
            repository_key.full_name,
            number,
            published_comment.comment_id,
            exc_info=True,
        )


def publish_decision_answer(
    decision_message: str,
    no_result_reason: str,
    publisher: Publisher,
    comment_store: PullRequestCommentStore,
    event: PullRequestEvent | IssueCommentEvent,
    run_id: str,
) -> None:
    """Answer a decision command whose check has no result to show; an error is only logged.

    The answer speaks about the command, not about a commit, so a new head cannot make it stale.
    """
    answer = PlannedComment(
        body=render_decision_comment(decision_message, run_id, no_result_reason), head_sha=None
    )
    try:
        publish_planned_comment(answer, publisher, comment_store, event, run_id)
    # Exception on purpose: the run has ended already, and its own outcome or error must be the
    # one that is recorded, not a second error of this extra comment.
    except Exception:
        logger.exception("run %s: the decision command could not be answered", run_id)


def name_run_trigger(event: PullRequestEvent | IssueCommentEvent) -> RunTrigger:
    """Return what started the run, as the history stores it."""
    if isinstance(event, PullRequestEvent):
        # cast() only tells the type checker: the route lets only the actions of
        # PULL_REQUEST_ACTIONS through, and each of them is a RunTrigger.
        return cast(RunTrigger, event.action)
    if read_comment_trigger(event.comment.body) is Trigger.DECISION_COMMAND:
        return "decision_command"
    return "comment_command"


def make_run_record(
    *,
    event: PullRequestEvent | IssueCommentEvent,
    run_id: str,
    delivery_id: str | None,
    llm_client: LLMClient,
    check_prompt_version: str,
    progress: RunProgress,
    outcome: RunOutcome,
    error_type: str | None,
) -> RunRecord:
    """Return the record of a finished run; only a published run keeps its statuses."""
    if outcome == "published":
        document_checks = progress.document_checks
    else:
        # A failed or skipped run published no result, so its statuses were never shown and must
        # not count as the PR's last check.
        document_checks = []
    return RunRecord(
        run_id=run_id,
        repository=RepositoryKey(
            host=GITHUB_HOST, external_id=event.repository.id, full_name=event.repository.full_name
        ),
        pull_request_number=read_pull_request_number(event),
        trigger=name_run_trigger(event),
        delivery_id=delivery_id,
        base_sha=progress.base_sha,
        head_sha=progress.head_sha,
        diff_hash=progress.diff_hash,
        diff_characters=progress.diff_characters,
        masked_secret_counts=progress.masked_secret_counts,
        check_prompt_version=choose_check_prompt_version(progress, check_prompt_version),
        provider=llm_client.provider,
        model=llm_client.model,
        outcome=outcome,
        error_type=error_type,
        made_llm_call=bool(choose_entries_of_kind(progress.ledger_entries, "llm")),
        cost_usd=compute_run_cost(progress.ledger_entries),
        started_at=progress.started_at,
        finished_at=datetime.now(UTC),
        document_checks=document_checks,
    )


def choose_check_prompt_version(progress: RunProgress, default_version: str) -> str:
    """Return the check prompt the run used: the retrieved-code one for a PR over the size cap."""
    if progress.check_prompt_version is not None:
        return progress.check_prompt_version
    else:
        return default_version


def save_run_record(run_history: RunHistory | None, run: RunRecord) -> None:
    """Store the finished run; a lost record is logged, never raised: the PR has its comment."""
    if run_history is None:
        # File storage keeps no history.
        return
    try:
        run_history.save_run(LOCAL_TENANT_ID, run)
    except StorageWriteError:
        logger.warning("run %s: could not store the run record", run.run_id, exc_info=True)


def check_and_publish(
    event: PullRequestEvent | IssueCommentEvent,
    diff_source: DiffSource,
    publisher: Publisher,
    read_file_text: FileTextReader,
    llm_client: LLMClient,
    storage: WebhookStorage,
    check_prompt_version: str,
    run_id: str,
    progress: RunProgress,
    read_tracker_task: TaskReader | None = None,
) -> RunOutcome | None:
    """Build the comment under the PR's lock and publish it; return how the run ended.

    None means the event asked for no check (no linked document, a trigger switched off), so
    there is no run to record.
    """
    repository = event.repository.full_name
    number = read_pull_request_number(event)
    # One tenant for every repository until GitHub App installations are mapped to tenants.
    lock_key = PullRequestLockKey(
        tenant_id=LOCAL_TENANT_ID, repository_id=event.repository.id, pull_request_number=number
    )
    # Around the whole run, the publishing too: the cache lookup, the paid call and the comment of
    # one PR happen one run at a time, so a PR is billed once per head (AP-7) and has one visible
    # comment (F-14).
    with storage.pull_request_lock.hold(lock_key):
        try:
            planned_comment = build_comment_for_event(
                event,
                diff_source,
                read_file_text,
                llm_client,
                storage,
                check_prompt_version,
                run_id,
                progress,
                read_tracker_task=read_tracker_task,
            )
            if planned_comment is None:
                return None
            is_stale = has_head_moved(planned_comment, diff_source, repository, number)
        except Exception:
            # Still under the lock, like every comment of this PR.
            if progress.decision_message is not None:
                publish_decision_answer(
                    progress.decision_message,
                    CHECK_FAILED_REASON,
                    publisher,
                    storage.pull_request_comments,
                    event,
                    run_id,
                )
            raise
        # A push during the check: its own delivery waits for this lock and checks the new head.
        # This older result must not overwrite that comment. That run knows nothing about a
        # decision command of this one, so the command is answered here.
        if is_stale:
            logger.info(
                "run %s: %s#%d: the head moved from %s during the check: no result published",
                run_id,
                repository,
                number,
                planned_comment.head_sha,
            )
            if progress.decision_message is not None:
                publish_decision_answer(
                    progress.decision_message,
                    HEAD_MOVED_REASON,
                    publisher,
                    storage.pull_request_comments,
                    event,
                    run_id,
                )
            return "skipped"
        publish_planned_comment(
            planned_comment, publisher, storage.pull_request_comments, event, run_id
        )
    logger.info("run %s: %s#%d: comment published", run_id, repository, number)
    if planned_comment.is_failure:
        return "failed"
    if planned_comment.is_problem:
        return "problem_comment"
    return "published"


def process_pull_request_event(
    event: PullRequestEvent | IssueCommentEvent,
    diff_source: DiffSource,
    publisher: Publisher,
    read_file_text: FileTextReader,
    llm_client: LLMClient,
    storage: WebhookStorage,
    check_prompt_version: str = PROMPT_VERSION,
    run_id: str | None = None,
    delivery_id: str | None = None,
    read_tracker_task: TaskReader | None = None,
) -> RunOutcome | None:
    """Run the whole check for one event and publish one PR comment; never raises (PRD F-12, F-14).

    Every dependency is a parameter, so the function does not know whether a FastAPI background
    task, a queue worker or a test called it. The whole run holds the PR's lock (ADR-0019). When
    the run ends, one record of it goes to the run history. Returns how the run ended, so the
    caller can mark its delivery; None when the event asked for no check. read_tracker_task
    reads the Jira card a branch links to; None when this server has no Jira login.
    """
    if run_id is None:
        run_id = new_run_id()
    progress = RunProgress(started_at=datetime.now(UTC))
    error_type = None
    # Everything is built first and published in one step at the end, so a failed run leaves the
    # old comment as it was: half a result would look like a full one (ARCHITECTURE §8). Two
    # exceptions, and the run is still "failed": a failed code search of a PR over the size cap
    # publishes one line that says so, because that PR has no other way to be checked; and a
    # decision command is answered, because its author must learn whether it counts.
    try:
        outcome = check_and_publish(
            event,
            diff_source,
            publisher,
            read_file_text,
            llm_client,
            storage,
            check_prompt_version,
            run_id,
            progress,
            read_tracker_task=read_tracker_task,
        )
    # Exception on purpose: GitHub already has its 202, so no caller would ever see this error.
    except Exception as error:
        logger.exception(
            "run %s: check of %s#%d failed, no result published",
            run_id,
            event.repository.full_name,
            read_pull_request_number(event),
        )
        outcome = "failed"
        # The class name only: the message may quote PR content, and the history keeps none.
        error_type = type(error).__name__
    if outcome is None:
        return None
    if outcome == "failed" and error_type is None:
        # A run that failed but said why in the PR comment raised nothing: its progress names it.
        # A skipped run may hold an error too (the code search failed, then a push arrived), but
        # the history keeps an error only for a failed run; the log has the full text.
        error_type = progress.error_type
    run = make_run_record(
        event=event,
        run_id=run_id,
        delivery_id=delivery_id,
        llm_client=llm_client,
        check_prompt_version=check_prompt_version,
        progress=progress,
        outcome=outcome,
        error_type=error_type,
    )
    save_run_record(storage.run_history, run)
    return outcome


def read_pull_request_merge(event: PullRequestEvent) -> PullRequestMerge | None:
    """Return the merge a closed pull_request event reports, or None for a PR closed unmerged."""
    pull_request = event.pull_request
    if not pull_request.merged:
        return None
    if pull_request.merged_at is None or pull_request.merge_commit_sha is None:
        # GitHub sends both with every merged PR; without them the merge cannot be recorded.
        raise ValueError(f"merged PR #{pull_request.number} has no merge time or merge commit")
    return PullRequestMerge(
        repository=RepositoryKey(
            host=GITHUB_HOST, external_id=event.repository.id, full_name=event.repository.full_name
        ),
        pull_request_number=pull_request.number,
        merged_at=pull_request.merged_at,
        merge_commit_sha=pull_request.merge_commit_sha,
    )
