import httpx
import pytest

from experiments import github_api_probe
from experiments.github_api_probe import GitHubRequestError

PULL_REQUEST = {
    "title": "Fix prompts",
    "state": "closed",
    "merged": True,
    "changed_files": 2,
    "base": {"ref": "3.14", "sha": "base-sha"},
    "head": {"ref": "backport-3.14", "sha": "head-sha"},
}


def make_file(number: int, **fields) -> dict:
    """Return one item of the PR files list, as GitHub sends it."""
    changed_file = {
        "filename": f"file_{number}.py",
        "status": "modified",
        "additions": 1,
        "deletions": 0,
        "patch": "@@ -1 +1 @@\n-old\n+new",
    }
    changed_file.update(fields)
    return changed_file


def make_client(handler) -> httpx.Client:
    """Return a client whose requests go to handler instead of the network."""
    return httpx.Client(
        base_url=github_api_probe.GITHUB_API_URL, transport=httpx.MockTransport(handler)
    )


def serve_file_pages(total_files: int, requested_pages: list[int]):
    """Return a handler that serves total_files files in pages of 100 and records page numbers."""

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        requested_pages.append(page)
        first = (page - 1) * github_api_probe.FILES_PER_PAGE
        last = min(first + github_api_probe.FILES_PER_PAGE, total_files)
        files = [make_file(number) for number in range(first, last)]
        return httpx.Response(200, json=files, headers={"x-ratelimit-remaining": str(60 - page)})

    return handler


def fetch_files(handler, max_files: int | None = None) -> github_api_probe.FileListing:
    """Run fetch_pull_request_files against handler."""
    with make_client(handler) as client:
        return github_api_probe.fetch_pull_request_files(client, "python/cpython", 1, max_files)


def test_files_are_read_until_a_short_page():
    requested_pages: list[int] = []
    listing = fetch_files(serve_file_pages(250, requested_pages))

    assert len(listing.files) == 250
    assert listing.pages_read == 3
    assert requested_pages == [1, 2, 3]
    # The rate limit is read from the last answer, not the first.
    assert listing.last_headers["x-ratelimit-remaining"] == "57"


def test_full_last_page_needs_one_more_empty_page():
    requested_pages: list[int] = []
    listing = fetch_files(serve_file_pages(100, requested_pages))

    assert len(listing.files) == 100
    assert requested_pages == [1, 2]


def test_max_files_stops_paging_and_cuts_the_list():
    requested_pages: list[int] = []
    listing = fetch_files(serve_file_pages(250, requested_pages), max_files=120)

    assert len(listing.files) == 120
    assert requested_pages == [1, 2]


def test_answer_that_is_not_a_list_is_an_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"message": "unexpected"})

    with pytest.raises(GitHubRequestError, match="expected a list"):
        fetch_files(handler)


def fetch_error(response: httpx.Response) -> str:
    """Return the error message fetch_json raises for this answer."""
    with (
        make_client(lambda request: response) as client,
        pytest.raises(GitHubRequestError) as error_info,
    ):
        github_api_probe.fetch_json(client, "/repos/python/cpython/pulls/1")
    return str(error_info.value)


def test_404_says_not_found_or_private():
    message = fetch_error(httpx.Response(404, json={"message": "Not Found"}))

    assert message == "not found — or private and you have no access"


@pytest.mark.parametrize("status_code", [403, 429])
def test_spent_rate_limit_says_when_it_resets(status_code):
    reset_seconds = 1793124602
    headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset_seconds)}

    message = fetch_error(httpx.Response(status_code, headers=headers, json={"message": "x"}))

    expected_time = github_api_probe.format_reset_time(str(reset_seconds))
    assert message == f"rate limit reached, resets at {expected_time}"


def test_403_with_requests_left_shows_githubs_message():
    headers = {"x-ratelimit-remaining": "42"}

    message = fetch_error(httpx.Response(403, headers=headers, json={"message": "Forbidden"}))

    assert message == "HTTP 403: Forbidden"


def test_server_error_without_json_shows_the_reason():
    message = fetch_error(httpx.Response(502, text="<html>Bad gateway</html>"))

    assert message == "HTTP 502: Bad Gateway"


@pytest.mark.parametrize(
    ("network_error", "expected_start"),
    [
        (httpx.ReadTimeout("slow"), "GitHub did not answer in 10 s"),
        (httpx.ConnectError("no route"), "network error: no route"),
    ],
)
def test_network_problems_become_one_line(network_error, expected_start):
    def handler(request: httpx.Request) -> httpx.Response:
        raise network_error

    with (
        make_client(handler) as client,
        pytest.raises(GitHubRequestError, match=f"^{expected_start}"),
    ):
        github_api_probe.fetch_json(client, "/repos/python/cpython/pulls/1")


def test_reset_time_without_header_is_unknown():
    assert github_api_probe.format_reset_time(None) == "an unknown time"
    assert github_api_probe.format_reset_time("soon") == "an unknown time"


def test_code_change_skips_files_without_patch():
    binary_file = make_file(2, filename="logo.png", status="added")
    # GitHub sends no `patch` for a binary file.
    del binary_file["patch"]
    files = [make_file(1), binary_file]

    code_change = github_api_probe.build_code_change(PULL_REQUEST, files)

    assert code_change.changed_files == ("file_1.py", "logo.png")
    assert "logo.png" not in code_change.diff
    assert code_change.diff == (
        "diff --git a/file_1.py b/file_1.py\n"
        "--- a/file_1.py\n"
        "+++ b/file_1.py\n"
        "@@ -1 +1 @@\n-old\n+new\n"
    )
    assert code_change.base_ref == "3.14"
    assert code_change.merge_base_sha == "base-sha"
    assert code_change.head_sha == "head-sha"


@pytest.mark.parametrize(
    ("fields", "expected_header"),
    [
        ({"status": "added"}, "--- /dev/null\n+++ b/file_1.py\n"),
        ({"status": "removed"}, "--- a/file_1.py\n+++ /dev/null\n"),
        (
            {"status": "renamed", "previous_filename": "old.py"},
            "diff --git a/old.py b/file_1.py\n--- a/old.py\n+++ b/file_1.py\n",
        ),
    ],
)
def test_file_diff_headers_follow_the_status(fields, expected_header):
    assert expected_header in github_api_probe.make_file_diff(make_file(1, **fields))


@pytest.mark.parametrize(
    "argv",
    [
        ["python", "1"],
        ["python/cpython/extra", "1"],
        ["python/..", "1"],
        ["python/cpython", "0"],
        ["python/cpython", "abc"],
        ["python/cpython", "1", "--max-files", "0"],
    ],
)
def test_bad_arguments_exit_with_code_2(argv):
    with pytest.raises(SystemExit) as exit_info:
        github_api_probe.parse_arguments(argv)

    assert exit_info.value.code == 2


def test_good_arguments_are_read():
    arguments = github_api_probe.parse_arguments(["python/cpython", "160546", "--max-files", "5"])

    assert arguments.repository == "python/cpython"
    assert arguments.pr_number == 160546
    assert arguments.max_files == 5
