"""Probe the GitHub REST API: read one public PR and its changed files without a token.

Experiment that prepared adapters/vcs/github.py. Nothing in src/ imports it.

Run from the repo root:
    uv run python experiments/github_api_probe.py python/cpython 160546
    uv run python experiments/github_api_probe.py python/cpython 160546 --max-files 5

Without a token GitHub allows 60 requests per hour per IP address. The probe makes one request for
the PR and one per page of files (100 files per page). GitHub lists at most 3000 files of a PR.

What the API gives compared to local_git.get_code_change() (printed at the end as a CodeChange):
- no merge-base SHA: `base.sha` is a commit of the base branch, not always its tip and not always
  the commit the PR branch started from, so the CodeChange gets a different value in merge_base_sha;
- gaps in the diff: files without `patch` (binary, very large, pure renames) are skipped;
- a thinner diff: `patch` has no `diff --git`, `index` or mode lines, so the probe rebuilds the
  first three header lines; file modes and blob hashes are lost.
"""

import argparse
import io
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any, NamedTuple

import httpx

from prdrift.config import configure_logging
from prdrift.domain.models import CodeChange

logger = logging.getLogger(__name__)

GITHUB_API_URL = "https://api.github.com"
REQUEST_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    # GitHub rejects requests without a User-Agent.
    "User-Agent": "prdrift-probe",
}
REQUEST_TIMEOUT_SECONDS = 10.0
# The largest page GitHub allows; a shorter page means it was the last one.
FILES_PER_PAGE = 100
# "owner/repo" from the command line goes into the URL path, so only the characters GitHub allows
# in these names are accepted; "." and ".." are rejected below, they would change the path.
REPOSITORY_PATTERN = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$")


class GitHubRequestError(RuntimeError):
    """A GitHub request failed; the message is one line for the user."""


class FileListing(NamedTuple):
    """The files of a PR, how many pages were read, and the headers of the last answer."""

    files: list[dict[str, Any]]
    pages_read: int
    last_headers: httpx.Headers


def format_reset_time(reset_header: str | None) -> str:
    """Turn the x-ratelimit-reset header (Unix seconds) into local "HH:MM"."""
    if reset_header is None or not reset_header.isdigit():
        return "an unknown time"
    # astimezone() without an argument converts to the computer's own time zone.
    return datetime.fromtimestamp(int(reset_header), tz=UTC).astimezone().strftime("%H:%M")


def read_github_message(response: httpx.Response) -> str:
    """Return the `message` field of GitHub's error JSON, or the HTTP reason if there is none."""
    try:
        body = response.json()
    except ValueError:
        # A proxy or a GitHub outage page can answer with HTML instead of JSON.
        return response.reason_phrase
    if isinstance(body, dict) and isinstance(body.get("message"), str):
        return body["message"]
    return response.reason_phrase


def describe_error_response(response: httpx.Response) -> str:
    """Explain a 4xx or 5xx answer in one line."""
    if response.status_code == 404:
        # GitHub answers 404, not 403, for a private repository: it does not reveal that it exists.
        return "not found — or private and you have no access"
    # GitHub sends rate-limit headers with every answer; only "0 remaining" means the limit is hit.
    # A secondary limit (too many requests at once) keeps requests left and falls to the last line.
    if response.status_code in (403, 429) and response.headers.get("x-ratelimit-remaining") == "0":
        reset_time = format_reset_time(response.headers.get("x-ratelimit-reset"))
        return f"rate limit reached, resets at {reset_time}"
    return f"HTTP {response.status_code}: {read_github_message(response)}"


def fetch_json(
    client: httpx.Client, path: str, params: dict[str, int] | None = None
) -> tuple[Any, httpx.Headers]:
    """GET one API path and return the parsed JSON and the answer's headers."""
    logger.debug("GET %s %s", path, params or "")
    try:
        response = client.get(path, params=params)
    # TimeoutException is a kind of RequestError, so it must be caught first.
    except httpx.TimeoutException as error:
        raise GitHubRequestError(
            f"GitHub did not answer in {REQUEST_TIMEOUT_SECONDS:.0f} s"
        ) from error
    except httpx.RequestError as error:
        raise GitHubRequestError(f"network error: {error}") from error
    if response.is_error:
        raise GitHubRequestError(describe_error_response(response))
    return response.json(), response.headers


def fetch_pull_request(
    client: httpx.Client, repository: str, number: int
) -> tuple[dict[str, Any], httpx.Headers]:
    """Return the PR's JSON and the answer's headers."""
    return fetch_json(client, f"/repos/{repository}/pulls/{number}")


def fetch_pull_request_files(
    client: httpx.Client, repository: str, number: int, max_files: int | None
) -> FileListing:
    """Read the PR's files page by page until the last page or until max_files are read."""
    files: list[dict[str, Any]] = []
    page = 1
    while True:
        page_files, headers = fetch_json(
            client,
            f"/repos/{repository}/pulls/{number}/files",
            params={"per_page": FILES_PER_PAGE, "page": page},
        )
        if not isinstance(page_files, list):
            raise GitHubRequestError(f"expected a list of files, got {type(page_files).__name__}")
        files.extend(page_files)
        is_last_page = len(page_files) < FILES_PER_PAGE
        has_enough_files = max_files is not None and len(files) >= max_files
        if is_last_page or has_enough_files:
            break
        page += 1
    if max_files is not None:
        files = files[:max_files]
    return FileListing(files=files, pages_read=page, last_headers=headers)


def make_file_diff(changed_file: dict[str, Any]) -> str:
    """Return one file's diff with the header lines that the API's `patch` field leaves out."""
    new_name = changed_file["filename"]
    old_name = changed_file.get("previous_filename", new_name)
    old_path = "/dev/null" if changed_file["status"] == "added" else f"a/{old_name}"
    new_path = "/dev/null" if changed_file["status"] == "removed" else f"b/{new_name}"
    # `patch` has no newline at the end; git's diff has one after every line.
    return (
        f"diff --git a/{old_name} b/{new_name}\n"
        f"--- {old_path}\n"
        f"+++ {new_path}\n"
        f"{changed_file['patch']}\n"
    )


def build_code_change(pull_request: dict[str, Any], files: list[dict[str, Any]]) -> CodeChange:
    """Build the CodeChange that local_git.get_code_change() would return, from API data."""
    files_with_patch = [changed_file for changed_file in files if "patch" in changed_file]
    return CodeChange(
        base_ref=pull_request["base"]["ref"],
        head_ref=pull_request["head"]["ref"],
        # Not the merge base: the PR JSON has no merge-base SHA (see the module docstring).
        merge_base_sha=pull_request["base"]["sha"],
        head_sha=pull_request["head"]["sha"],
        changed_files=tuple(changed_file["filename"] for changed_file in files),
        diff="".join(make_file_diff(changed_file) for changed_file in files_with_patch),
    )


def print_pull_request(pull_request: dict[str, Any]) -> None:
    """Print the PR fields the probe looks at."""
    state = pull_request["state"]
    if pull_request.get("merged"):
        state += " (merged)"
    print(f"title:         {pull_request['title']}")
    print(f"state:         {state}")
    print(f"base ref:      {pull_request['base']['ref']}")
    print(f"head sha:      {pull_request['head']['sha']}")
    print(f"changed files: {pull_request['changed_files']}")


def print_files(listing: FileListing, max_files: int | None) -> None:
    """Print one line per file, then the total and the number of pages read."""
    for changed_file in listing.files:
        line = (
            f"{changed_file['status']:<9} +{changed_file['additions']:<5} "
            f"-{changed_file['deletions']:<5} {changed_file['filename']}"
        )
        if "previous_filename" in changed_file:
            line += f" (from {changed_file['previous_filename']})"
        print(line)
    total = f"total: {len(listing.files)} files, {listing.pages_read} page(s) read"
    if max_files is not None and len(listing.files) == max_files:
        total += f" (stopped at --max-files {max_files})"
    print(total)


def print_rate_limit(headers: httpx.Headers) -> None:
    """Print how many requests are left this hour and when the limit resets."""
    remaining = headers.get("x-ratelimit-remaining", "?")
    limit = headers.get("x-ratelimit-limit", "?")
    reset_time = format_reset_time(headers.get("x-ratelimit-reset"))
    print(f"rate limit: {remaining}/{limit} left, resets at {reset_time}")


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    """Read owner/repo, the PR number and --max-files; stop with exit code 2 on bad input."""
    parser = argparse.ArgumentParser(description="Read one public PR through the GitHub REST API.")
    parser.add_argument("repository", help="owner/repo, e.g. python/cpython")
    parser.add_argument("pr_number", type=int, help="PR number, e.g. 160546")
    parser.add_argument("--max-files", type=int, help="stop after this many files")
    arguments = parser.parse_args(argv)
    repository_name = arguments.repository.partition("/")[2]
    if not REPOSITORY_PATTERN.match(arguments.repository) or repository_name in (".", ".."):
        parser.error(f"repository must look like owner/repo, got {arguments.repository!r}")
    if arguments.pr_number < 1:
        parser.error("pr_number must be 1 or more")
    if arguments.max_files is not None and arguments.max_files < 1:
        parser.error("--max-files must be 1 or more")
    return arguments


def main() -> None:
    """Command-line entry: print the PR, its files, the rate limit and the CodeChange size."""
    arguments = parse_arguments()
    configure_logging()
    # PR titles and file names can be in any language, and the error lines use "—"; the Windows
    # console code page cannot print all of them.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    if isinstance(sys.stderr, io.TextIOWrapper):
        sys.stderr.reconfigure(encoding="utf-8")
    with httpx.Client(
        base_url=GITHUB_API_URL,
        headers=REQUEST_HEADERS,
        timeout=REQUEST_TIMEOUT_SECONDS,
        # A renamed repository answers 301 with the new address.
        follow_redirects=True,
    ) as client:
        try:
            pull_request, _ = fetch_pull_request(client, arguments.repository, arguments.pr_number)
            print_pull_request(pull_request)
            print()
            listing = fetch_pull_request_files(
                client, arguments.repository, arguments.pr_number, arguments.max_files
            )
        except GitHubRequestError as error:
            # A wrong number or a network problem is not a program bug: one line, no traceback.
            sys.exit(f"error: {error}")
    print_files(listing, arguments.max_files)
    print()
    print_rate_limit(listing.last_headers)

    code_change = build_code_change(pull_request, listing.files)
    skipped_count = sum(1 for changed_file in listing.files if "patch" not in changed_file)
    print(f"CodeChange diff: {len(code_change.diff)} characters")
    print(f"files without patch (skipped): {skipped_count}")


if __name__ == "__main__":
    main()
