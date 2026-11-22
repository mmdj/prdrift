"""Test doubles shared by several test files."""

from typing import Any, Self

from prdrift.application.llm_client import LLMAnswer
from prdrift.application.publisher import PullRequestComment
from prdrift.domain.models import CodeChange, Requirement
from prdrift.domain.requirements import make_quote_key


def make_requirement(
    req_id: str = "REQ-001",
    text: str = "Some rule.",
    quote: str = "x",
    category: str = "functional",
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


class FakeLLMClient:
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


class FakeGitHubClient:
    """Stands in for GitHubClient: DiffSource, Publisher and the file reader in one object.

    files maps (path, commit) to the text, so a file read from the wrong commit is not found.
    file_errors maps (path, commit) to the error reading that file raises.
    Pass change_error to make get_pull_request_change() raise, and publish_error for the comment.
    current_head_sha is what the PR's head is when the run is about to publish (a push during
    the check); by default it is the head of code_change.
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
    ) -> None:
        self.code_change = code_change
        self.files = files or {}
        self.file_errors = file_errors or {}
        self.change_error = change_error
        self.publish_error = publish_error
        self.current_head_sha = current_head_sha
        self.change_requests: list[tuple[str, int]] = []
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

    def get_pull_request_head_sha(self, repository: str, number: int) -> str:
        """Return the head the PR has now: current_head_sha, or the head of code_change."""
        if self.current_head_sha is not None:
            return self.current_head_sha
        assert self.code_change is not None, "this test did not expect the head to be read"
        return self.code_change.head_sha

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
