"""The history of PR checks: one record per finished run, and the merges of PRs (ADR-0016).

A run collects what it learns in a RunProgress while it works and turns it into one RunRecord when
it ends, so the store writes each run once and never updates it (docs/db_schema_draft.md §2.7).
The history is the base of "changed since the last check" (PRD OQ-16) and of the feature state
built from merged evidence (ADR-0016).

No raw diff is kept (NFR-7): a record holds the diff's hash and size, and each status holds only
the few verbatim diff lines the model quoted as evidence.

The RunHistory port has one implementation, the Postgres tables (adapters/storage/
postgres_records.py). File storage keeps no history: the webhook then gets None instead of a
store, and the run writes nothing, and "prdrift checklist" needs PRDRIFT_STORAGE=postgres.
"""

from abc import abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

from prdrift.application.accounting import LedgerEntry
from prdrift.application.code_selection import SelectedChunkRecord
from prdrift.application.snapshot_store import DocumentKey, RepositoryKey
from prdrift.domain.checklist import JudgedStatus
from prdrift.domain.models import CheckResult, CodeChange
from prdrift.domain.secret_filter import FilteredDiff, SecretKind
from prdrift.domain.snapshot import compute_sha256

# How a run ended. published: the check (or the answer to a command) is in the PR comment.
# problem_comment: the PR comment says why nothing was checked. failed: an error, no result
# published. skipped: a push came during the check, so the older result was not published.
# After a decision command, a failed or skipped run still answers the command in the PR.
RunOutcome = Literal["published", "problem_comment", "failed", "skipped"]
# What started a run: a pull_request action, or a PR comment command.
RunTrigger = Literal[
    "opened",
    "reopened",
    "synchronize",
    "ready_for_review",
    "comment_command",
    "decision_command",
]


@dataclass(frozen=True)
class DocumentCheckRecord:
    """One linked document checked by a run: which stored list, and what the check said."""

    # The stored requirement set the PR was checked against.
    requirement_set_id: int
    # The exact-cache key of the check; the diff is inside it only as a hash.
    cache_key: str
    # True when the check came from the exact cache and cost no LLM call.
    from_cache: bool
    check_result: CheckResult
    # For a PR over the size cap: the chunks each requirement was checked on, by req_id, as
    # hashes, places and scores (no code, NFR-7). None for a check of the whole diff.
    code_selection: dict[str, list[SelectedChunkRecord]] | None = None


@dataclass
class RunProgress:
    """What a run has learned so far; a plain mutable object that the run steps fill in."""

    started_at: datetime
    # The commit the config and the PRDs are read at: the base branch's head when the run started.
    base_sha: str | None = None
    head_sha: str | None = None
    # sha256 and length of the diff: the diff itself is never stored (NFR-7).
    diff_hash: str | None = None
    diff_characters: int | None = None
    # How many secret values of each kind the secret filter masked in the diff, or in the files
    # chunked for a PR over the size cap; never the values.
    masked_secret_counts: dict[SecretKind, int] = field(default_factory=dict)
    # The check prompt version, when it is not the run's default: a PR over the size cap is checked
    # with the retrieved-code prompt.
    check_prompt_version: str | None = None
    # The error class of a run that failed but still said why in the PR comment (a failed code
    # search); None when the run raised, which the caller records itself. Not stored when a new
    # push then made the run "skipped": only a failed run has an error in the history.
    error_type: str | None = None
    # The answer to the decision command of this run, for the PR comment. Kept here, so the person
    # still gets it when the check that follows the decision fails or is skipped.
    decision_message: str | None = None
    # The ledger entries of this run, for its cost: every LLM call and, once the run embeds, the
    # entry of its embeddings (LedgerEntry.call_kind tells them apart).
    ledger_entries: list[LedgerEntry] = field(default_factory=list)
    document_checks: list[DocumentCheckRecord] = field(default_factory=list)

    def note_code_change(self, code_change: CodeChange) -> None:
        """Remember the head commit and the size of the diff, but not the diff.

        Not the base commit: base_sha is the commit the config and the PRDs were read at, and
        code_change does not know it.
        """
        self.head_sha = code_change.head_sha
        self.diff_hash = compute_sha256(code_change.diff.encode("utf-8"))
        self.diff_characters = len(code_change.diff)

    def note_secret_filter(self, filtered_diff: FilteredDiff) -> None:
        """Remember how many secret values of each kind were masked, but not the values."""
        self.masked_secret_counts = dict(filtered_diff.masked_counts)

    def add_document_check(self, document_check: DocumentCheckRecord) -> None:
        """Remember one document check; a second check of the same set is dropped.

        .prdrift.yml may name one PRD in two entries with other paths. Both give the same set and
        the same check, and the history keeps one row per set and run.
        """
        is_set_recorded = any(
            recorded.requirement_set_id == document_check.requirement_set_id
            for recorded in self.document_checks
        )
        if not is_set_recorded:
            self.document_checks.append(document_check)


@dataclass(frozen=True)
class RunRecord:
    """One finished run of a PR check, as it is stored."""

    run_id: str
    repository: RepositoryKey
    pull_request_number: int
    trigger: RunTrigger
    # The webhook delivery that started the run; None when the caller did not pass one.
    delivery_id: str | None
    base_sha: str | None
    head_sha: str | None
    diff_hash: str | None
    diff_characters: int | None
    # Secret values masked in the diff before it was sent, per kind; empty when none were found.
    masked_secret_counts: dict[SecretKind, int]
    check_prompt_version: str
    provider: str
    model: str
    outcome: RunOutcome
    # The exception class name of a failed run.
    error_type: str | None
    made_llm_call: bool
    # None: a free provider, or a paid call without token counts.
    cost_usd: float | None
    started_at: datetime
    finished_at: datetime
    # Only a published run keeps its checks: the statuses are what the PR was shown.
    document_checks: list[DocumentCheckRecord]


@dataclass(frozen=True)
class PullRequestMerge:
    """A PR merged into its base branch: the code it carried is now part of the product."""

    repository: RepositoryKey
    pull_request_number: int
    merged_at: datetime
    # The commit GitHub made (or picked) for the merge.
    merge_commit_sha: str


class RunHistory(Protocol):
    """Anything that keeps finished runs and PR merges."""

    @abstractmethod
    def save_run(self, tenant_id: str, run: RunRecord) -> None:
        """Store the run with its document checks and statuses, all or none.

        Raise StorageWriteError when it cannot be written: the caller decides what that means.
        """
        ...

    @abstractmethod
    def save_merge(self, tenant_id: str, merge: PullRequestMerge) -> bool:
        """Store the merge; return False when this PR's merge was stored before.

        Raise StorageWriteError when it cannot be written.
        """
        ...

    @abstractmethod
    def load_latest_statuses(
        self, tenant_id: str, document: DocumentKey, up_to_version: int
    ) -> list[JudgedStatus]:
        """Return what the living checklist needs: at most four statuses per requirement id.

        Only the newest published run of each PR counts, among the runs that checked a version of
        the document up to this one. Per requirement id: the two latest DONE or CONTRADICTED and
        the two latest other statuses; "latest" is the finish time, then the higher run id. Two and
        not one, because the caller may add a newer run of one PR, which replaces that PR's status
        here, and then the next PR must still be known. domain/checklist.py chooses which to show.
        """
        ...
