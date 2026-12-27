"""Test doubles shared by several test files.

Every fake names the port it stands in for as its base class, as GitHubClient and the LLM
adapters do. mypy then checks each fake method against the port, and a fake that lacks a port
method is abstract, so "uv run mypy" reports it wherever the fake is created: a port change breaks
the fake at check time, not in the middle of a test run.
"""

import hashlib
import math
from collections.abc import Sequence
from typing import Any, Self

from prdrift.application.diff_source import DiffSource
from prdrift.application.embedder import Embedder
from prdrift.application.llm_client import LLMAnswer, LLMClient
from prdrift.application.publisher import Publisher, PullRequestComment
from prdrift.application.run_history import PullRequestMerge, RunHistory, RunRecord
from prdrift.application.search_queries import QueryRewrite, SearchQueryCache, SearchQueryKey
from prdrift.application.snapshot_store import (
    DecisionSource,
    DocumentKey,
    DocumentReviewState,
    ExtractionKey,
    RequirementSet,
    SnapshotStore,
)
from prdrift.domain.checklist import JudgedStatus
from prdrift.domain.diff import PullRequestFiles, parse_unified_diff
from prdrift.domain.models import (
    Category,
    CodeChange,
    PullRequestRefs,
    Requirement,
    RequirementDecision,
    Snapshot,
)
from prdrift.domain.requirements import make_quote_key


def make_requirement(
    req_id: str = "REQ-001",
    text: str = "Some rule.",
    quote: str = "x",
    category: Category = "functional",
    **other_fields: Any,
) -> Requirement:
    """Build a Requirement the way our code does: the quote_key always comes from the quote."""
    return Requirement(
        req_id=req_id,
        text=text,
        quote=quote,
        quote_key=make_quote_key(quote),
        category=category,
        **other_fields,
    )


class FakeLLMClient(LLMClient):
    """Stands in for a real LLMClient: returns a fixed JSON text, counts calls, keeps the prompts.

    The default provider is a free one ("ollama"), so the accounting wrapper needs no price for it.
    Pass error to make every call raise that exception instead of answering.
    """

    def __init__(
        self,
        answer_text: str,
        provider: str = "ollama",
        model: str = "fake-model",
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        error: Exception | None = None,
    ) -> None:
        self.answer_text = answer_text
        self.provider = provider
        self.model = model
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.error = error
        self.call_count = 0
        self.prompts: list[str] = []

    def ask_for_json(self, prompt: str, json_schema: dict[str, Any]) -> LLMAnswer:
        """Record the call and return the fixed answer, or raise the given error."""
        self.call_count += 1
        self.prompts.append(prompt)
        if self.error is not None:
            raise self.error
        return LLMAnswer(
            text=self.answer_text,
            provider=self.provider,
            model=self.model,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            duration_ms=0,
            stop_reason="stop",
        )


class FakeGitHubClient(DiffSource, Publisher):
    """Stands in for GitHubClient: DiffSource, Publisher and the file reader in one object.

    files maps (path, commit) to the text, so a file read from the wrong commit is not found.
    file_errors maps (path, commit) to the error reading that file raises.
    Pass change_error to make get_pull_request_change() raise, and publish_error for the comment.
    current_head_sha is what the PR's head is when the run is about to publish (a push during
    the check); by default it is the head of code_change.
    base_branch_head_sha is the last commit of the PR's base branch; branch_error is raised
    instead of it.
    Like GitHubClient, it creates a comment when no stored comment is given or the result
    fingerprint changed (the old one counts as minimized), and updates the stored one otherwise:
    created_comment_count tells whether two runs made two comments, stored_comments what each
    publish was given.
    """

    def __init__(
        self,
        code_change: CodeChange | None = None,
        files: dict[tuple[str, str], str] | None = None,
        file_errors: dict[tuple[str, str], Exception] | None = None,
        change_error: Exception | None = None,
        publish_error: Exception | None = None,
        current_head_sha: str | None = None,
        pull_request_files: PullRequestFiles | None = None,
        base_branch_head_sha: str | None = None,
        branch_error: Exception | None = None,
    ) -> None:
        self.code_change = code_change
        self.pull_request_files = pull_request_files
        self.files = files or {}
        self.file_errors = file_errors or {}
        self.change_error = change_error
        self.publish_error = publish_error
        self.current_head_sha = current_head_sha
        self.base_branch_head_sha = base_branch_head_sha
        self.branch_error = branch_error
        self.branch_requests: list[tuple[str, str]] = []
        self.refs_requests: list[tuple[str, int]] = []
        self.change_requests: list[tuple[str, int]] = []
        self.file_list_requests: list[tuple[str, int]] = []
        self.file_requests: list[tuple[str, str, str]] = []
        self.published: list[tuple[str, int, str]] = []
        self.stored_comments: list[PullRequestComment | None] = []
        self.created_comment_count = 0
        self.is_closed = False

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exception_info: object) -> None:
        self.is_closed = True

    def get_pull_request_change(self, repository: str, number: int) -> CodeChange:
        """Record the request and return the fixed change, or raise the given error."""
        self.change_requests.append((repository, number))
        if self.change_error is not None:
            raise self.change_error
        assert self.code_change is not None, "this test did not expect a change to be read"
        return self.code_change

    def get_pull_request_refs(self, repository: str, number: int) -> PullRequestRefs:
        """Record the request and return the branches and the head commit of code_change."""
        self.refs_requests.append((repository, number))
        assert self.code_change is not None, "this test did not expect the refs to be read"
        return PullRequestRefs(
            base_ref=self.code_change.base_ref,
            head_ref=self.code_change.head_ref,
            head_sha=self.code_change.head_sha,
        )

    def list_pull_request_files(self, repository: str, number: int) -> PullRequestFiles:
        """Record the request and return the fixed file list, or the files of code_change's diff.

        GitHub lists the same files, with the same patches, that its whole diff holds.
        """
        self.file_list_requests.append((repository, number))
        if self.pull_request_files is not None:
            return self.pull_request_files
        assert self.code_change is not None, "this test did not expect a file list"
        changed_files = tuple(parse_unified_diff(self.code_change.diff))
        return PullRequestFiles(changed_files=changed_files, total_file_count=len(changed_files))

    def get_pull_request_head_sha(self, repository: str, number: int) -> str:
        """Return the head the PR has now: current_head_sha, or the head of code_change."""
        if self.current_head_sha is not None:
            return self.current_head_sha
        assert self.code_change is not None, "this test did not expect the head to be read"
        return self.code_change.head_sha

    def get_branch_head_sha(self, repository: str, branch: str) -> str:
        """Record the request and return the base branch's last commit, or raise the given error."""
        self.branch_requests.append((repository, branch))
        if self.branch_error is not None:
            raise self.branch_error
        assert self.base_branch_head_sha is not None, "this test did not expect a branch to be read"
        return self.base_branch_head_sha

    def get_file_text(self, repository: str, path: str, ref: str) -> str | None:
        """Record the request and return the file's text at that commit, None, or the given error."""
        self.file_requests.append((repository, path, ref))
        file_error = self.file_errors.get((path, ref))
        if file_error is not None:
            raise file_error
        return self.files.get((path, ref))

    def publish_pull_request_comment(
        self,
        repository: str,
        number: int,
        body: str,
        *,
        result_fingerprint: str,
        stored_comment: PullRequestComment | None,
    ) -> PullRequestComment:
        """Record the comment and return the one it is in now, or raise the given error."""
        if self.publish_error is not None:
            raise self.publish_error
        self.published.append((repository, number, body))
        self.stored_comments.append(stored_comment)
        if stored_comment is not None and stored_comment.result_fingerprint == result_fingerprint:
            return stored_comment
        self.created_comment_count += 1
        comment_id = self.created_comment_count
        return PullRequestComment(
            comment_id=comment_id, node_id=f"IC_{comment_id}", result_fingerprint=result_fingerprint
        )


def make_unexpected_call_error(method_name: str) -> AssertionError:
    """Return the error a fake raises for a port method its test does not expect."""
    return AssertionError(f"this test did not expect {method_name}()")


class UnusedSnapshotStore(SnapshotStore):
    """A SnapshotStore whose every method fails the test; a fake overrides what its test uses.

    A fake that serves two methods still satisfies the whole port this way, so mypy can check it.
    """

    # The port declares this attribute, so a fake needs a value, or mypy calls it abstract. True,
    # as in the Postgres store: the fakes built on this class stand in for a store with decisions.
    keeps_approvals = True

    def find_snapshot_by_source_hash(self, tenant_id: str, source_hash: str) -> Snapshot | None:
        raise make_unexpected_call_error("find_snapshot_by_source_hash")

    def load_requirements(self, tenant_id: str, key: ExtractionKey) -> list[Requirement] | None:
        raise make_unexpected_call_error("load_requirements")

    def save_ingest_result(
        self,
        tenant_id: str,
        document: DocumentKey,
        snapshot: Snapshot,
        requirement_set: RequirementSet,
    ) -> list[Requirement]:
        raise make_unexpected_call_error("save_ingest_result")

    def load_document_review(
        self, tenant_id: str, document: DocumentKey
    ) -> DocumentReviewState | None:
        raise make_unexpected_call_error("load_document_review")

    def load_document_version(
        self, tenant_id: str, document: DocumentKey, version_number: int
    ) -> DocumentReviewState | None:
        raise make_unexpected_call_error("load_document_version")

    def save_requirement_decisions(
        self,
        tenant_id: str,
        set_id: int,
        decisions: list[RequirementDecision],
        decided_by: str,
        source: DecisionSource,
    ) -> None:
        raise make_unexpected_call_error("save_requirement_decisions")


class UnusedRunHistory(RunHistory):
    """A RunHistory whose every method fails the test; a fake overrides what its test uses."""

    def save_run(self, tenant_id: str, run: RunRecord) -> None:
        raise make_unexpected_call_error("save_run")

    def save_merge(self, tenant_id: str, merge: PullRequestMerge) -> bool:
        raise make_unexpected_call_error("save_merge")

    def load_latest_statuses(
        self, tenant_id: str, document: DocumentKey, up_to_version: int
    ) -> list[JudgedStatus]:
        raise make_unexpected_call_error("load_latest_statuses")


class FakeDiagnostic:
    """psycopg's error details: only the field find_constraint_name() reads."""

    def __init__(self, constraint_name: object) -> None:
        self.constraint_name = constraint_name


class FakeDriverError(Exception):
    """A driver error as psycopg raises it, with the details in .diag."""

    def __init__(self, constraint_name: object) -> None:
        super().__init__("refused")
        self.diag = FakeDiagnostic(constraint_name)


class FakeEmbedder(Embedder):
    """Stands in for a real Embedder: the same text always gives the same unit vector, no model.

    The numbers come from a hash of the text, so they carry no meaning: two paraphrases are not
    close. Use it where a test needs vectors, not where it needs similar texts to be similar.
    """

    # Like the local model: nothing leaves the machine and nothing costs money.
    provider = "local"

    def __init__(
        self,
        vector_size: int = 8,
        model_name: str = "fake-embedding-model",
        model_revision: str = "fake-revision",
    ) -> None:
        self.model_name = model_name
        self.revision = model_revision
        self.size = vector_size
        # The texts of every embed() call, in order.
        self.calls: list[list[str]] = []

    @property
    def model_revision(self) -> str:
        """Return the revision given at creation."""
        return self.revision

    @property
    def vector_size(self) -> int:
        """Return the size given at creation."""
        return self.size

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one hash-based unit vector per text; a blank text gets a zero vector."""
        self.calls.append(list(texts))
        return [self.make_vector(text) for text in texts]

    def make_vector(self, text: str) -> list[float]:
        """Return a unit vector made from the SHA-256 hash of the text."""
        if not text.strip():
            return [0.0] * self.size
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        # One byte per number, from -1.0 to 1.0; the digest is repeated for sizes above 32.
        numbers = [digest[index % len(digest)] / 127.5 - 1.0 for index in range(self.size)]
        length = math.hypot(*numbers)
        return [number / length for number in numbers]


class ClosingFakeEmbedder(FakeEmbedder):
    """A FakeEmbedder that remembers it was closed; closing may fail with the given error."""

    def __init__(
        self, model_name: str = "fake-embedding-model", close_error: Exception | None = None
    ) -> None:
        super().__init__(model_name=model_name)
        self.close_error = close_error
        self.is_closed = False

    def close(self) -> None:
        """Remember the call, then raise the error if there is one."""
        self.is_closed = True
        if self.close_error is not None:
            raise self.close_error


class InMemorySearchQueryCache(SearchQueryCache):
    """Stands in for the search query cache: entries in a dict, saves counted.

    Pass save_error to make every save raise it, as a full disk or a stopped database would.
    """

    def __init__(self, save_error: Exception | None = None) -> None:
        self.entries: dict[tuple[str, str], QueryRewrite] = {}
        self.save_error = save_error
        self.save_count = 0

    def load_query_rewrite(self, tenant_id: str, key: SearchQueryKey) -> QueryRewrite | None:
        """Return the entry of this tenant and key, or None."""
        return self.entries.get((tenant_id, key.query_key))

    def save_query_rewrite(
        self, tenant_id: str, key: SearchQueryKey, query_rewrite: QueryRewrite
    ) -> None:
        """Keep the entry, or raise the given error."""
        self.save_count += 1
        if self.save_error is not None:
            raise self.save_error
        self.entries[(tenant_id, key.query_key)] = query_rewrite
