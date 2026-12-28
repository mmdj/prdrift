"""GitHub adapter: read a PR's diff and files, and keep one visible PRDrift comment (PRD F-14).

GitHubClient implements two ports: DiffSource (application/diff_source.py) and Publisher
(application/publisher.py). It talks to the GitHub REST API with httpx and a fine-grained personal
access token (PRDRIFT_GITHUB_TOKEN; the GitHub App replaces it at M7).

What the API gives compared to local_git.get_code_change():
- the diff is the same three-dot diff from the merge base that GitHub shows in "Files changed";
- the PR JSON's `base.sha` is never used. It is not always the tip of the base branch: GitHub can
  keep an old commit there after the branch moved, even after a new push to the PR, and its docs do
  not say when it changes. get_branch_head_sha() gives the tip;
- a diff of more than about 300 files or 20 000 lines is refused with 406: DiffTooLargeError, and
  the caller builds the diff from the file list instead (ADR-0015);
- the file list (list_pull_request_files()) still works for such a PR: up to 3000 files, each
  with its own patch, except binary files and very large ones, where GitHub leaves it out.

The token lives only in the client's default headers: it is never stored on the object, logged or
put in an error message.
"""

import base64
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Self
from urllib.parse import quote

import httpx

from prdrift.application.diff_source import (
    CodeHostError,
    CodeHostSetupError,
    CodeHostTemporaryError,
    DiffSource,
    DiffTooLargeError,
    UnusableFileError,
)
from prdrift.application.publisher import Publisher, PullRequestComment
from prdrift.config import check_repository_path
from prdrift.domain.diff import (
    ChangedFile,
    ChangeKind,
    LineRange,
    PullRequestFiles,
    find_changed_line_ranges,
)
from prdrift.domain.models import CodeChange, PullRequestRefs
from prdrift.domain.pull_request_comment import (
    PULL_REQUEST_COMMENT_MARKER,
    make_result_fingerprint,
)

logger = logging.getLogger(__name__)

GITHUB_API_URL = "https://api.github.com"
JSON_MEDIA_TYPE = "application/vnd.github+json"
DIFF_MEDIA_TYPE = "application/vnd.github.diff"
# Longest wait for one GitHub request. GitHub answers in well under a second; a large diff takes a
# few seconds. Like the LLM clients, opening the connection has its own, shorter limit.
DEFAULT_TIMEOUT_SECONDS = 30.0
CONNECT_TIMEOUT_SECONDS = 10.0
# The largest page GitHub allows; a shorter page means it was the last one.
ITEMS_PER_PAGE = 100
# GitHub lists at most 3000 files of a PR, whatever page is asked for.
MAX_PULL_REQUEST_FILES = 3000
# GitHub's file statuses and what they are in a git diff. "copied" is a new file made from another
# one; "changed" is a change of the file mode only.
CHANGE_KINDS: dict[str, ChangeKind] = {
    "added": "added",
    "removed": "deleted",
    "modified": "modified",
    "renamed": "renamed",
    "copied": "added",
    "changed": "modified",
    "unchanged": "modified",
}
# Statuses where "changes": 0 means the content stayed as it was, so a missing patch hides nothing.
# With any other status, a missing patch and zero changed lines is how GitHub shows a binary file.
SAME_CONTENT_STATUSES = frozenset({"renamed", "copied", "changed", "unchanged"})
# The git object id of an empty file: the same in every repository, because git computes it from
# the content only. GitHub sends no patch for an empty file either, and this tells it from a binary.
EMPTY_FILE_SHA = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
# The fallback search reads at most this many comments of a PR; the limit stops an endless loop.
# Normally no search runs: the stored comment id is enough (ADR-0020).
MAX_COMMENTS_READ = 3000
# GitHub's GraphQL API: the REST API cannot minimize a comment. Same token, same timeout.
GRAPHQL_PATH = "/graphql"
# OUTDATED is the reason GitHub shows: "This comment was marked as outdated".
MINIMIZE_COMMENT_MUTATION = (
    "mutation($id: ID!) { minimizeComment(input: {subjectId: $id, classifier: OUTDATED}) "
    "{ minimizedComment { isMinimized } } }"
)
# The Contents API sends the text of a file only up to 1 MB; above that "content" comes back empty.
MAX_FILE_BYTES = 1_000_000
# The repository goes into the URL path, so only the characters GitHub allows in names pass;
# "." and ".." as the repository name are refused below, they would change the path.
REPOSITORY_PATTERN = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+")


def check_repository(repository: str) -> None:
    """Raise ValueError unless repository looks like "owner/repo"."""
    repository_name = repository.partition("/")[2]
    # fullmatch(), not match() with "$": "$" also matches before a final "\n".
    if not REPOSITORY_PATTERN.fullmatch(repository) or repository_name in (".", ".."):
        raise ValueError(f"repository must look like owner/repo, got {repository!r}")


def check_pull_request_number(number: int) -> None:
    """Raise ValueError unless number is a PR number (1 or more)."""
    # bool is a kind of int in Python, and True would read as PR number 1.
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        raise ValueError(f"PR number must be 1 or more, got {number!r}")


def read_github_message(response: httpx.Response) -> str:
    """Return the `message` field of GitHub's error JSON, or the HTTP reason if there is none."""
    try:
        body = response.json()
    except ValueError:
        # A proxy or a GitHub outage page can answer with HTML instead of JSON.
        return response.reason_phrase
    if isinstance(body, dict):
        message = body.get("message")
        if isinstance(message, str):
            return message
    return response.reason_phrase


def read_retry_time(headers: httpx.Headers) -> datetime | None:
    """Return when GitHub allows the next request (UTC), from its rate-limit headers, or None.

    The order is GitHub's own: "retry-after" first, then the reset time of a used-up hourly limit.
    """
    # A secondary rate limit (too many requests at once) says how many seconds to wait. The hourly
    # reset time comes with every answer, so it is only the answer when nothing is left.
    retry_after_text = headers.get("retry-after", "")
    if retry_after_text.isdigit():
        return datetime.now(UTC) + timedelta(seconds=int(retry_after_text))
    reset_text = headers.get("x-ratelimit-reset", "")
    if headers.get("x-ratelimit-remaining") == "0" and reset_text.isdigit():
        return datetime.fromtimestamp(int(reset_text), tz=UTC)
    return None


def is_rate_limited(response: httpx.Response) -> bool:
    """True for a 429, and for a 403 that GitHub sent because of a rate limit, not access."""
    if response.status_code == 429:
        return True
    if response.status_code != 403:
        return False
    # GitHub sends rate-limit headers with every answer; only "0 remaining" means the limit is hit.
    # A secondary limit keeps requests left but says "retry-after", or only says so in its message.
    if response.headers.get("x-ratelimit-remaining") == "0":
        return True
    if "retry-after" in response.headers:
        return True
    return "rate limit" in read_github_message(response).lower()


def decode_file_content(file_info: Any, what: str) -> str:
    """Return the text from a Contents API answer; raise CodeHostError if it holds no usable text.

    UnusableFileError when the file itself is the problem (people in the repository can fix it),
    a plain CodeHostError when GitHub's answer is broken.
    """
    # A folder comes back as a list; a symlink or a submodule has another "type".
    if not isinstance(file_info, dict) or file_info.get("type") != "file":
        raise UnusableFileError(f"{what} is not a file")
    file_size = file_info.get("size", 0)
    if file_size > MAX_FILE_BYTES:
        raise UnusableFileError(
            f"{what}: {file_size} bytes, more than the limit of {MAX_FILE_BYTES}"
        )
    if file_info.get("encoding") != "base64":
        raise CodeHostError(f"GitHub sent no base64 content for {what}")
    try:
        file_bytes = base64.b64decode(file_info.get("content", ""))
    except ValueError as error:
        raise CodeHostError(f"GitHub sent broken base64 content for {what}") from error
    try:
        # "utf-8-sig" also drops the byte order mark that Windows Notepad may add.
        return file_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise UnusableFileError(f"{what} is not UTF-8 text") from None


def raise_for_error_status(response: httpx.Response, what: str) -> None:
    """Raise the matching CodeHostError for a 4xx or 5xx answer; do nothing for a success.

    what names the repository or the PR ("owner/repo#7"); the token never appears in a message.
    """
    if not response.is_error:
        return
    status_code = response.status_code
    if status_code == 401:
        raise CodeHostSetupError(
            f"GitHub rejected the token for {what} (401): check PRDRIFT_GITHUB_TOKEN; "
            "it may be wrong or expired"
        )
    if status_code == 404:
        # GitHub answers 404, not 403, for a private repository the token cannot see.
        raise CodeHostSetupError(
            f"{what} not found (404), or the token has no access to it: "
            "check the name and the token's repository access"
        )
    if is_rate_limited(response):
        retry_at = read_retry_time(response.headers)
        if retry_at is None:
            # GitHub's advice when it gives no time: wait at least one minute.
            when = "in a minute or later"
        else:
            when = f"after {retry_at:%H:%M} UTC"
        raise CodeHostTemporaryError(
            f"GitHub rate limit reached for {what}; try again {when}", retry_at=retry_at
        )
    if status_code == 403:
        raise CodeHostSetupError(
            f"GitHub refused access to {what} (403): {read_github_message(response)}; "
            "check the token's permissions"
        )
    if status_code >= 500:
        raise CodeHostTemporaryError(
            f"GitHub failed on {what} (HTTP {status_code}); try again later"
        )
    raise CodeHostError(
        f"GitHub answered HTTP {status_code} for {what}: {read_github_message(response)}"
    )


class GitHubClient(DiffSource, Publisher):
    """The GitHub REST API behind the DiffSource and Publisher ports."""

    def __init__(
        self,
        token: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Prepare a client; no request is sent yet. Tests pass an httpx.MockTransport."""
        if not token:
            raise ValueError("a GitHub token is needed: set PRDRIFT_GITHUB_TOKEN")
        self.timeout_seconds = timeout_seconds
        timeout = httpx.Timeout(
            timeout_seconds, connect=min(CONNECT_TIMEOUT_SECONDS, timeout_seconds)
        )
        self.http_client = httpx.Client(
            base_url=GITHUB_API_URL,
            headers={
                "Accept": JSON_MEDIA_TYPE,
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": "2022-11-28",
                # GitHub rejects requests without a User-Agent.
                "User-Agent": "prdrift",
            },
            timeout=timeout,
            transport=transport,
            # A renamed repository answers 301 with the new address.
            follow_redirects=True,
        )
        # The login of the token's own user, read once (see find_own_comment()).
        self.own_login: str | None = None

    def close(self) -> None:
        """Close the connections of the HTTP client."""
        self.http_client.close()

    def __enter__(self) -> Self:
        """Let the client be used in a with-block, which closes it at the end."""
        return self

    def __exit__(self, *exception_info: object) -> None:
        """Close the client when the with-block ends, also after an error."""
        self.close()

    def send(
        self,
        method: str,
        path: str,
        what: str,
        params: dict[str, int | str] | None = None,
        json_body: dict[str, Any] | None = None,
        accept: str = JSON_MEDIA_TYPE,
        allow_not_found: bool = False,
    ) -> httpx.Response:
        """Send one request and return a successful answer; raise a CodeHostError otherwise.

        With allow_not_found a 404 is returned too: the caller expects that the thing may not exist.
        """
        # The path and the parameters only: the headers hold the token.
        logger.debug("GitHub %s %s %s", method, path, params or "")
        try:
            response = self.http_client.request(
                method, path, params=params, json=json_body, headers={"Accept": accept}
            )
        # TimeoutException is a kind of RequestError, so it must be caught first.
        except httpx.TimeoutException as error:
            raise CodeHostTemporaryError(
                f"GitHub did not answer in {self.timeout_seconds:.0f} s for {what}; try again later"
            ) from error
        except httpx.RequestError as error:
            raise CodeHostTemporaryError(
                f"cannot reach GitHub for {what}: {type(error).__name__}; try again later"
            ) from error
        if response.status_code == 406 and accept == DIFF_MEDIA_TYPE:
            # Expected for very large PRs, not a failure: the caller builds the diff from the
            # file list instead (ADR-0015). A 406 on any other request is a real error, below.
            raise DiffTooLargeError(
                f"{what}: GitHub does not return a diff this large (406, more than about "
                "300 files or 20 000 lines)"
            )
        if response.status_code == 404 and allow_not_found:
            return response
        raise_for_error_status(response, what)
        return response

    def read_json(
        self,
        path: str,
        what: str,
        params: dict[str, int | str] | None = None,
        allow_not_found: bool = False,
    ) -> Any:
        """GET one API path and return its JSON, or None for an allowed 404."""
        response = self.send("GET", path, what, params=params, allow_not_found=allow_not_found)
        if response.status_code == 404:
            return None
        try:
            return response.json()
        except ValueError as error:
            # A proxy can answer 200 with an HTML page.
            raise CodeHostError(f"GitHub sent no JSON for {what}") from error

    def read_all_pages(self, path: str, what: str, max_items: int) -> list[dict[str, Any]]:
        """Read a list page by page, until a short page or until max_items are read."""
        items: list[dict[str, Any]] = []
        page = 1
        while len(items) < max_items:
            page_items = self.read_json(
                path, what, params={"per_page": ITEMS_PER_PAGE, "page": page}
            )
            if not isinstance(page_items, list):
                raise CodeHostError(
                    f"GitHub sent {type(page_items).__name__} instead of a list for {what}"
                )
            items.extend(page_items)
            if len(page_items) < ITEMS_PER_PAGE:
                break
            page += 1
        if len(items) >= max_items:
            logger.warning("%s: stopped after %d items; the list may go on", what, max_items)
        return items[:max_items]

    def get_pull_request_change(self, repository: str, number: int) -> CodeChange:
        """Return the PR's diff from the merge base and its changed files (DiffSource)."""
        check_repository(repository)
        check_pull_request_number(number)
        what = f"{repository}#{number}"
        path = f"/repos/{repository}/pulls/{number}"

        refs = convert_pull_request_refs(self.read_json(path, what))
        # The same address with another Accept header returns the diff as plain text.
        diff_response = self.send("GET", path, what, accept=DIFF_MEDIA_TYPE)
        files = self.read_all_pages(f"{path}/files", what, MAX_PULL_REQUEST_FILES)

        return CodeChange(
            **refs.model_dump(),
            changed_files=tuple(changed_file["filename"] for changed_file in files),
            diff=diff_response.text,
        )

    def get_pull_request_refs(self, repository: str, number: int) -> PullRequestRefs:
        """Return the PR's branches and head commit from the PR JSON alone (DiffSource)."""
        check_repository(repository)
        check_pull_request_number(number)
        what = f"{repository}#{number}"
        return convert_pull_request_refs(
            self.read_json(f"/repos/{repository}/pulls/{number}", what)
        )

    def list_pull_request_files(self, repository: str, number: int) -> PullRequestFiles:
        """Return the PR's changed files with their patches, up to 3000 (DiffSource)."""
        check_repository(repository)
        check_pull_request_number(number)
        what = f"{repository}#{number}"
        path = f"/repos/{repository}/pulls/{number}"

        # The PR JSON says how many files the PR changed, so a list cut at 3000 is noticed.
        pull_request = self.read_json(path, what)
        file_infos = self.read_all_pages(f"{path}/files", what, MAX_PULL_REQUEST_FILES)
        changed_files = tuple(convert_listed_file(file_info, what) for file_info in file_infos)
        total_file_count = pull_request.get("changed_files")
        # bool is a kind of int; a strange answer falls back to the files actually listed.
        if isinstance(total_file_count, bool) or not isinstance(total_file_count, int):
            total_file_count = len(changed_files)
        if total_file_count > len(changed_files):
            logger.warning(
                "%s: GitHub listed %d of %d changed files; the rest are not read",
                what,
                len(changed_files),
                total_file_count,
            )
        return PullRequestFiles(
            changed_files=changed_files,
            total_file_count=max(total_file_count, len(changed_files)),
        )

    def get_pull_request_head_sha(self, repository: str, number: int) -> str:
        """Return the SHA of the PR's last commit as it is now (DiffSource)."""
        check_repository(repository)
        check_pull_request_number(number)
        # Only the PR JSON: no diff and no file list, so the check before publishing stays cheap.
        what = f"{repository}#{number}"
        pull_request = self.read_json(f"/repos/{repository}/pulls/{number}", what)
        head_sha = pull_request["head"]["sha"]
        # The caller compares it with the SHA of the checked commit, so it must be text.
        if not isinstance(head_sha, str):
            raise CodeHostError(f"GitHub sent no head commit for {what}")
        return head_sha

    def get_branch_head_sha(self, repository: str, branch: str) -> str:
        """Return the SHA of the branch's last commit as it is now (DiffSource)."""
        check_repository(repository)
        if not branch.strip():
            raise ValueError("branch must not be empty")
        what = f"branch {branch} in {repository}"
        # "heads/" asks for a branch only: a tag with the same name cannot answer instead.
        # quote() keeps "/" but encodes "#" and other characters that would change the URL.
        branch_info = self.read_json(f"/repos/{repository}/git/ref/heads/{quote(branch)}", what)
        try:
            head_sha = branch_info["object"]["sha"]
        except (KeyError, TypeError) as error:
            raise CodeHostError(f"GitHub sent no commit for {what}") from error
        if not isinstance(head_sha, str):
            raise CodeHostError(f"GitHub sent no commit for {what}")
        return head_sha

    def get_file_text(self, repository: str, path: str, ref: str) -> str | None:
        """Return the text of a file at a commit or branch, or None if GitHub answers 404.

        GitHub answers 404 for a missing file, a missing ref and a repository the token cannot
        see, and does not say which. So None is logged: a lost token access is found in the log.
        A path our check refuses raises UnusableFileError: git on Linux allows names like "a:b.py",
        so it is a problem of that one file, not of the whole run.
        """
        check_repository(repository)
        try:
            check_repository_path(path)
        except ValueError as error:
            raise UnusableFileError(f"the path of a file in {repository} {error}") from error
        if not ref.strip():
            raise ValueError("ref must not be empty")
        what = f"{path} in {repository}"
        # quote() keeps "/" but encodes "?", "#" and spaces, which would change the URL's meaning.
        file_info = self.read_json(
            f"/repos/{repository}/contents/{quote(path)}",
            what,
            params={"ref": ref},
            allow_not_found=True,
        )
        if file_info is None:
            logger.info("%s: GitHub answered 404 at %s", what, ref)
            return None
        return decode_file_content(file_info, what)

    def read_own_login(self) -> str:
        """Return the login of the token's own user; asked once, then kept."""
        if self.own_login is None:
            user = self.read_json("/user", "the token's own user")
            self.own_login = user["login"]
        return self.own_login

    def find_own_comment(self, repository: str, number: int) -> PullRequestComment | None:
        """Return our newest comment on the PR, or None; raise CodeHostError if it may be unread.

        Ours means: written by the token's own user and holding the marker. Anyone can paste the
        marker into a comment; checking the author keeps us from overwriting someone else's text.
        The newest one, because the earlier ones are minimized as outdated (ADR-0020). Used only
        when no comment is stored for the PR, or the stored one is gone.
        """
        own_login = self.read_own_login()
        what = f"{repository}#{number} comments"
        # A PR is an issue too: its conversation comments live under /issues/. GitHub lists them
        # oldest first and this endpoint cannot sort, so the newest match is the last one.
        comments = self.read_all_pages(
            f"/repos/{repository}/issues/{number}/comments", what, MAX_COMMENTS_READ
        )
        own_comments = [comment for comment in comments if is_own_comment(comment, own_login)]
        if own_comments:
            return convert_comment(own_comments[-1])
        if len(comments) >= MAX_COMMENTS_READ:
            # Our comment may be further down the list, and a new one would then be a second
            # comment on every run. Publishing nothing is better; the error goes to the server log.
            raise CodeHostError(
                f"{what}: no PRDrift comment in the first {MAX_COMMENTS_READ}; ours may be "
                "further down, so nothing is published"
            )
        return None

    def create_comment(
        self, repository: str, number: int, body: str, result_fingerprint: str
    ) -> PullRequestComment:
        """Add a new comment at the bottom of the PR conversation and return it."""
        response = self.send(
            "POST",
            f"/repos/{repository}/issues/{number}/comments",
            f"{repository}#{number}",
            json_body={"body": body},
        )
        created_comment = response.json()
        logger.info(
            "%s#%d: PR comment created: %s", repository, number, created_comment["html_url"]
        )
        return convert_comment(created_comment, result_fingerprint)

    def update_comment(
        self, repository: str, comment: PullRequestComment, body: str, result_fingerprint: str
    ) -> PullRequestComment | None:
        """Replace the text of our comment and return it; None when GitHub answers 404 (deleted)."""
        response = self.send(
            "PATCH",
            f"/repos/{repository}/issues/comments/{comment.comment_id}",
            f"{repository} comment {comment.comment_id}",
            json_body={"body": body},
            allow_not_found=True,
        )
        if response.status_code == 404:
            return None
        logger.info("%s: PR comment %d updated", repository, comment.comment_id)
        return convert_comment(response.json(), result_fingerprint)

    def minimize_comment(self, node_id: str) -> None:
        """Fold a comment as outdated (GraphQL minimizeComment); raise CodeHostError if refused.

        The comment stays in the conversation as "marked as outdated" and opens on a click.
        Minimizing a comment that is minimized already succeeds (checked on GitHub 2026-11-22).
        """
        what = f"minimize comment {node_id}"
        response = self.send(
            "POST",
            GRAPHQL_PATH,
            what,
            json_body={"query": MINIMIZE_COMMENT_MUTATION, "variables": {"id": node_id}},
        )
        try:
            answer = response.json()
        except ValueError as error:
            raise CodeHostError(f"GitHub sent no JSON for {what}") from error
        # GraphQL answers HTTP 200 also when it fails: the failure is in the "errors" list.
        if not isinstance(answer, dict) or answer.get("errors"):
            raise CodeHostError(f"GitHub refused to {what}: {describe_graphql_errors(answer)}")

    def publish_on_comment(
        self,
        repository: str,
        number: int,
        comment: PullRequestComment,
        body: str,
        result_fingerprint: str,
    ) -> PullRequestComment | None:
        """Show the body through an existing comment of ours; None when that comment is gone.

        The same result updates the comment in place: an edit notifies nobody. A changed result
        folds the old comment and adds a new one, so the newest result is at the bottom.
        """
        if comment.result_fingerprint == result_fingerprint:
            return self.update_comment(repository, comment, body, result_fingerprint)
        try:
            self.minimize_comment(comment.node_id)
        except CodeHostError as error:
            # Never two visible PRDrift comments: without the fold the result stays where it is.
            updated_comment = self.update_comment(repository, comment, body, result_fingerprint)
            # A deleted comment cannot be minimized either; that is no problem with the token, so
            # the warning is only for a comment that still exists. The caller then searches.
            if updated_comment is not None:
                logger.warning(
                    "%s#%d: could not minimize comment %d (%s); updated it in place",
                    repository,
                    number,
                    comment.comment_id,
                    error,
                )
            return updated_comment
        return self.create_comment(repository, number, body, result_fingerprint)

    def publish_pull_request_comment(
        self,
        repository: str,
        number: int,
        body: str,
        *,
        result_fingerprint: str,
        stored_comment: PullRequestComment | None,
    ) -> PullRequestComment:
        """Publish the body as our one visible PR comment and return that comment (Publisher)."""
        check_repository(repository)
        check_pull_request_number(number)
        if PULL_REQUEST_COMMENT_MARKER not in body:
            # Without the marker the fallback search could not find this comment again.
            raise ValueError(f"the comment body must contain {PULL_REQUEST_COMMENT_MARKER!r}")

        if stored_comment is not None:
            # Requests by id only: no list of the PR's comments is read.
            published_comment = self.publish_on_comment(
                repository, number, stored_comment, body, result_fingerprint
            )
            if published_comment is not None:
                return published_comment
            logger.info(
                "%s#%d: stored comment %d is gone (404); searching for ours",
                repository,
                number,
                stored_comment.comment_id,
            )
        found_comment = self.find_own_comment(repository, number)
        if found_comment is not None:
            published_comment = self.publish_on_comment(
                repository, number, found_comment, body, result_fingerprint
            )
            if published_comment is not None:
                return published_comment
        return self.create_comment(repository, number, body, result_fingerprint)


def convert_pull_request_refs(pull_request: dict[str, Any]) -> PullRequestRefs:
    """Return the branches and the head commit of a PR from its JSON."""
    return PullRequestRefs(
        base_ref=pull_request["base"]["ref"],
        head_ref=pull_request["head"]["ref"],
        head_sha=pull_request["head"]["sha"],
    )


def convert_listed_file(file_info: dict[str, Any], what: str) -> ChangedFile:
    """Turn one item of GitHub's PR file list into a ChangedFile; raise CodeHostError if broken.

    GitHub leaves "patch" out of a binary file, an empty file and a file too large to show.
    "changes" tells the large file apart (it counts changed lines), and the empty file has the
    well-known git id of empty content.
    """
    path = file_info.get("filename")
    status = file_info.get("status")
    if not isinstance(path, str) or not path or not isinstance(status, str):
        raise CodeHostError(f"GitHub sent a file without a name or a status for {what}")
    change_kind = CHANGE_KINDS.get(status, "modified")
    # previous_path means "the path before a rename". A copied file also names its source, but
    # that source still exists, so it is not a previous path.
    previous_path = file_info.get("previous_filename")
    if not isinstance(previous_path, str) or previous_path == path or status == "copied":
        previous_path = None
    patch = file_info.get("patch")
    if isinstance(patch, str):
        patch = remove_windows_line_ends(patch)
    else:
        patch = None
    is_binary = False
    if patch is None and file_info.get("changes") == 0:
        if status in SAME_CONTENT_STATUSES or file_info.get("sha") == EMPTY_FILE_SHA:
            # A pure rename, a mode change or an empty file: read in full, there is just no hunk.
            patch = ""
        else:
            is_binary = True
    changed_line_ranges: tuple[LineRange, ...] = ()
    if patch:
        changed_line_ranges = find_changed_line_ranges(patch)
    return ChangedFile(
        path=path,
        previous_path=previous_path,
        change_kind=change_kind,
        is_binary=is_binary,
        changed_line_ranges=changed_line_ranges,
        patch=patch,
    )


def remove_windows_line_ends(patch: str) -> str:
    """Return a patch whose "\\r\\n" line ends are plain "\\n", as parse_unified_diff() gives them.

    A file with Windows line ends keeps "\\r" in GitHub's per-file patch, also at the end of its
    last line, which has no "\\n". The whole diff loses it when it is parsed, so without this the
    two ways of reading a PR (ADR-0015) would give different text for the same file.
    """
    return patch.replace("\r\n", "\n").removesuffix("\r")


def is_own_comment(comment: dict[str, Any], own_login: str) -> bool:
    """Say whether the token's own user wrote this comment and it holds the comment marker."""
    author = comment.get("user") or {}
    return author.get("login") == own_login and PULL_REQUEST_COMMENT_MARKER in comment.get(
        "body", ""
    )


def convert_comment(
    comment: dict[str, Any], result_fingerprint: str | None = None
) -> PullRequestComment:
    """Turn GitHub's comment JSON into a PullRequestComment.

    Without a given fingerprint it is computed from the comment's own body, so a comment found by
    search tells which result it shows.
    """
    if result_fingerprint is None:
        result_fingerprint = make_result_fingerprint(comment.get("body", ""))
    return PullRequestComment(
        comment_id=comment["id"],
        node_id=comment["node_id"],
        result_fingerprint=result_fingerprint,
    )


def describe_graphql_errors(answer: Any) -> str:
    """Return the messages of a GraphQL "errors" list, or a short note for a strange answer."""
    if not isinstance(answer, dict) or not isinstance(answer.get("errors"), list):
        return "unexpected answer"
    messages = [str(error.get("message", error)) for error in answer["errors"]]
    return "; ".join(messages)
