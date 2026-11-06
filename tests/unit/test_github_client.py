import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from prdrift.adapters.vcs import github
from prdrift.adapters.vcs.github import GitHubClient
from prdrift.application.diff_source import (
    CodeHostError,
    CodeHostSetupError,
    CodeHostTemporaryError,
    DiffSource,
    DiffTooLargeError,
)
from prdrift.application.publisher import Publisher
from prdrift.domain.pull_request_comment import PULL_REQUEST_COMMENT_MARKER

FIXTURES_DIR = Path(__file__).parents[1] / "fixtures" / "github"
REPOSITORY = "octo-sandbox/shop"
PULL_REQUEST_PATH = f"/repos/{REPOSITORY}/pulls/1"
COMMENTS_PATH = f"/repos/{REPOSITORY}/issues/1/comments"
# Looks like a real fine-grained token, so a leak into a message would be easy to spot.
TOKEN = "github_pat_TEST0000000000000000000000_secret"
BOT_LOGIN = "prdrift-bot"
COMMENT_BODY = f"{PULL_REQUEST_COMMENT_MARKER}\n### PRDrift: PRD check\nNew text."


def read_fixture_json(name: str):
    """Return a recorded-shape GitHub answer from tests/fixtures/github."""
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def read_fixture_text(name: str) -> str:
    """Return a text fixture, such as the diff."""
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def make_client(handler) -> GitHubClient:
    """Return a GitHubClient whose requests go to handler instead of the network."""
    return GitHubClient(TOKEN, transport=httpx.MockTransport(handler))


def make_comment(comment_id: int, login: str, body: str) -> dict:
    """Return one item of an issue's comment list, as GitHub sends it."""
    return {
        "id": comment_id,
        "html_url": f"https://github.com/{REPOSITORY}/pull/1#issuecomment-{comment_id}",
        "user": {"login": login, "type": "User"},
        "body": body,
    }


def make_file(number: int) -> dict:
    """Return one item of the PR files list."""
    return {"filename": f"src/file_{number}.py", "status": "modified", "patch": "@@ -1 +1 @@"}


def serve_pull_request(files_handler=None, diff_response=None):
    """Return a handler that serves the PR JSON, its diff and its files, and records requests."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == PULL_REQUEST_PATH:
            if request.headers["accept"] == github.DIFF_MEDIA_TYPE:
                if diff_response is not None:
                    return diff_response
                return httpx.Response(200, text=read_fixture_text("pull_request.diff"))
            return httpx.Response(200, json=read_fixture_json("pull_request.json"))
        if request.url.path == f"{PULL_REQUEST_PATH}/files":
            if files_handler is not None:
                return files_handler(request)
            return httpx.Response(200, json=read_fixture_json("files_page.json"))
        return httpx.Response(404, json={"message": "Not Found"})

    handler.requests = requests
    return handler


def serve_file_pages(total_files: int, requested_pages: list[int]):
    """Return a files handler that serves total_files files in pages of 100."""

    def files_handler(request: httpx.Request) -> httpx.Response:
        # Without per_page GitHub sends 30 files, and the 30-file page would look like the last one.
        assert request.url.params["per_page"] == "100"
        page = int(request.url.params["page"])
        requested_pages.append(page)
        first = (page - 1) * github.ITEMS_PER_PAGE
        last = min(first + github.ITEMS_PER_PAGE, total_files)
        return httpx.Response(200, json=[make_file(number) for number in range(first, last)])

    return files_handler


def serve_comments(comment_pages: list[list[dict]]):
    """Return a handler for /user and the comment list; it records POST and PATCH bodies."""
    sent: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/user":
            return httpx.Response(200, json={"login": BOT_LOGIN, "id": 42})
        if request.method == "GET" and request.url.path == COMMENTS_PATH:
            assert request.url.params["per_page"] == "100"
            page = int(request.url.params["page"])
            if page > len(comment_pages):
                return httpx.Response(200, json=[])
            return httpx.Response(200, json=comment_pages[page - 1])
        if request.method in ("POST", "PATCH"):
            body = json.loads(request.content)
            sent.append((request.method, request.url.path, body))
            return httpx.Response(
                201 if request.method == "POST" else 200,
                json=make_comment(999, BOT_LOGIN, body["body"]),
            )
        return httpx.Response(404, json={"message": "Not Found"})

    handler.sent = sent
    return handler


def test_the_client_implements_both_ports():
    assert DiffSource in GitHubClient.__mro__
    assert Publisher in GitHubClient.__mro__


def test_diff_and_files_are_read_into_a_code_change():
    handler = serve_pull_request()
    with make_client(handler) as client:
        code_change = client.get_pull_request_change(REPOSITORY, 1)

    assert code_change.base_ref == "main"
    assert code_change.head_ref == "case2-missing-cap"
    assert code_change.head_sha == "bb75076e0f3a6c1d2b4e5f60718293a4b5c6d7e8"
    # The PR JSON has no merge base; the tip of the base branch stands in for it.
    assert code_change.merge_base_sha == "ff5664b306b740eccca35407c8336783afa838d8"
    # A file without a patch (the binary logo) is still a changed file.
    assert code_change.changed_files == ("pricing.py", "assets/logo.png")
    assert code_change.diff == read_fixture_text("pull_request.diff")


def test_requests_carry_the_token_and_ask_for_the_diff_format():
    handler = serve_pull_request()
    with make_client(handler) as client:
        client.get_pull_request_change(REPOSITORY, 1)

    accept_headers = [request.headers["accept"] for request in handler.requests]
    assert accept_headers == [
        github.JSON_MEDIA_TYPE,
        github.DIFF_MEDIA_TYPE,
        github.JSON_MEDIA_TYPE,
    ]
    assert all(
        request.headers["authorization"] == f"Bearer {TOKEN}" for request in handler.requests
    )


def test_files_are_read_until_a_short_page():
    requested_pages: list[int] = []
    handler = serve_pull_request(files_handler=serve_file_pages(250, requested_pages))
    with make_client(handler) as client:
        code_change = client.get_pull_request_change(REPOSITORY, 1)

    assert len(code_change.changed_files) == 250
    assert requested_pages == [1, 2, 3]


def test_a_full_last_page_needs_one_more_empty_page():
    requested_pages: list[int] = []
    handler = serve_pull_request(files_handler=serve_file_pages(100, requested_pages))
    with make_client(handler) as client:
        code_change = client.get_pull_request_change(REPOSITORY, 1)

    assert len(code_change.changed_files) == 100
    assert requested_pages == [1, 2]


def test_files_stop_at_3000_even_if_pages_go_on():
    requested_pages: list[int] = []
    handler = serve_pull_request(files_handler=serve_file_pages(5000, requested_pages))
    with make_client(handler) as client:
        code_change = client.get_pull_request_change(REPOSITORY, 1)

    assert len(code_change.changed_files) == 3000
    assert requested_pages == list(range(1, 31))


def test_diff_too_large_raises_a_clear_error():
    handler = serve_pull_request(
        diff_response=httpx.Response(406, json={"message": "Sorry, the diff exceeded the maximum"})
    )
    with make_client(handler) as client, pytest.raises(DiffTooLargeError, match="#1.*406"):
        client.get_pull_request_change(REPOSITORY, 1)


def test_a_406_on_a_json_request_is_not_called_too_large():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(406, json={"message": "Not Acceptable"})

    with make_client(handler) as client, pytest.raises(CodeHostError) as error_info:
        client.get_pull_request_change(REPOSITORY, 1)

    assert not isinstance(error_info.value, DiffTooLargeError)


@pytest.mark.parametrize(
    ("status_code", "expected_text"), [(401, "rejected the token"), (404, "not found")]
)
def test_401_and_404_are_setup_errors_naming_the_repository_but_not_the_token(
    status_code, expected_text
):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json={"message": "Bad credentials"})

    with make_client(handler) as client, pytest.raises(CodeHostSetupError) as error_info:
        client.get_pull_request_change(REPOSITORY, 1)

    message = str(error_info.value)
    assert expected_text in message
    assert REPOSITORY in message
    assert TOKEN not in message


@pytest.mark.parametrize("status_code", [403, 429])
def test_rate_limit_is_a_temporary_error_with_the_reset_time(status_code):
    reset_at = datetime(2026, 11, 6, 14, 5, tzinfo=UTC)

    def handler(request: httpx.Request) -> httpx.Response:
        headers = {
            "x-ratelimit-remaining": "0",
            "x-ratelimit-reset": str(int(reset_at.timestamp())),
        }
        return httpx.Response(status_code, headers=headers, json={"message": "API rate limit"})

    with make_client(handler) as client, pytest.raises(CodeHostTemporaryError) as error_info:
        client.get_pull_request_change(REPOSITORY, 1)

    assert error_info.value.retry_at == reset_at
    assert "14:05 UTC" in str(error_info.value)


def answer_with(status_code: int, headers: dict[str, str], message: str):
    """Return a handler that gives every request the same error answer."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, headers=headers, json={"message": message})

    return handler


def test_a_secondary_limit_waits_retry_after_not_the_hourly_reset():
    # Requests are left this hour, so the hourly reset 50 minutes away is not the answer.
    reset_in_50_minutes = str(int(datetime.now(UTC).timestamp()) + 50 * 60)
    headers = {
        "x-ratelimit-remaining": "4000",
        "x-ratelimit-reset": reset_in_50_minutes,
        "retry-after": "60",
    }
    before = datetime.now(UTC)
    handler = answer_with(403, headers, "You have exceeded a secondary rate limit")
    with make_client(handler) as client, pytest.raises(CodeHostTemporaryError) as error_info:
        client.get_pull_request_change(REPOSITORY, 1)

    seconds_to_wait = (error_info.value.retry_at - before).total_seconds()
    assert 59 <= seconds_to_wait <= 65


def test_a_429_without_headers_is_still_temporary():
    handler = answer_with(429, {}, "Too Many Requests")
    with make_client(handler) as client, pytest.raises(CodeHostTemporaryError) as error_info:
        client.get_pull_request_change(REPOSITORY, 1)

    assert "in a minute" in str(error_info.value)

    assert error_info.value.retry_at is None


def test_a_403_that_names_a_rate_limit_is_temporary():
    handler = answer_with(403, {"x-ratelimit-remaining": "4000"}, "secondary rate limit")
    with make_client(handler) as client, pytest.raises(CodeHostTemporaryError):
        client.get_pull_request_change(REPOSITORY, 1)


def test_a_5xx_answer_is_a_temporary_error():
    handler = answer_with(502, {}, "Bad Gateway")
    with make_client(handler) as client, pytest.raises(CodeHostTemporaryError, match="HTTP 502"):
        client.get_pull_request_change(REPOSITORY, 1)


def test_a_network_error_is_a_temporary_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with make_client(handler) as client, pytest.raises(CodeHostTemporaryError, match="reach"):
        client.get_pull_request_change(REPOSITORY, 1)


def test_a_403_without_a_rate_limit_is_a_setup_error():
    # A fine-grained token without the "Pull requests" permission gets this answer.
    def handler(request: httpx.Request) -> httpx.Response:
        headers = {"x-ratelimit-remaining": "4999"}
        message = {"message": "Resource not accessible by personal access token"}
        return httpx.Response(403, headers=headers, json=message)

    with make_client(handler) as client, pytest.raises(CodeHostSetupError, match="permissions"):
        client.get_pull_request_change(REPOSITORY, 1)


def test_a_timeout_is_a_temporary_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with make_client(handler) as client, pytest.raises(CodeHostTemporaryError, match="30 s"):
        client.get_pull_request_change(REPOSITORY, 1)


@pytest.mark.parametrize("repository", ["octo-sandbox", "owner/..", "owner/repo/../x", "a b/c"])
def test_a_bad_repository_name_is_refused_before_any_request(repository):
    handler = serve_pull_request()
    with make_client(handler) as client, pytest.raises(ValueError, match="owner/repo"):
        client.get_pull_request_change(repository, 1)

    assert handler.requests == []


@pytest.mark.parametrize("number", [0, -1, True])
def test_a_bad_pull_request_number_is_refused(number):
    with make_client(serve_pull_request()) as client, pytest.raises(ValueError, match="PR number"):
        client.get_pull_request_change(REPOSITORY, number)


def test_an_empty_token_is_refused():
    with pytest.raises(ValueError, match="PRDRIFT_GITHUB_TOKEN"):
        GitHubClient("")


def test_a_comment_is_created_when_no_marker_is_found():
    handler = serve_comments([[make_comment(1, "octo-author", "Looks good")]])
    with make_client(handler) as client:
        url = client.publish_pull_request_comment(REPOSITORY, 1, COMMENT_BODY)

    assert handler.sent == [("POST", COMMENTS_PATH, {"body": COMMENT_BODY})]
    assert url.endswith("#issuecomment-999")


def test_our_comment_is_updated_when_the_marker_is_found_on_a_later_page():
    first_page = [make_comment(number, "octo-author", "chat") for number in range(100)]
    our_comment = make_comment(555, BOT_LOGIN, f"{PULL_REQUEST_COMMENT_MARKER}\nOld text.")
    handler = serve_comments([first_page, [our_comment]])
    with make_client(handler) as client:
        url = client.publish_pull_request_comment(REPOSITORY, 1, COMMENT_BODY)

    assert handler.sent == [
        ("PATCH", f"/repos/{REPOSITORY}/issues/comments/555", {"body": COMMENT_BODY})
    ]
    # The URL comes from GitHub's answer to the PATCH.
    assert url.endswith("#issuecomment-999")


def test_a_comment_by_another_user_with_the_marker_is_not_touched():
    copied_marker = make_comment(7, "octo-author", f"{PULL_REQUEST_COMMENT_MARKER}\nMy own text.")
    handler = serve_comments([[copied_marker]])
    with make_client(handler) as client:
        client.publish_pull_request_comment(REPOSITORY, 1, COMMENT_BODY)

    # A new comment of ours; comment 7 is never sent a PATCH.
    assert handler.sent == [("POST", COMMENTS_PATH, {"body": COMMENT_BODY})]


def test_a_body_without_the_marker_is_refused():
    handler = serve_comments([[]])
    with make_client(handler) as client, pytest.raises(ValueError, match="prdrift"):
        client.publish_pull_request_comment(REPOSITORY, 1, "No marker here.")

    assert handler.sent == []


def test_the_own_login_is_asked_once_for_two_comments():
    user_requests: list[httpx.Request] = []
    comments_handler = serve_comments([[]])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/user":
            user_requests.append(request)
        return comments_handler(request)

    with make_client(handler) as client:
        client.publish_pull_request_comment(REPOSITORY, 1, COMMENT_BODY)
        client.publish_pull_request_comment(REPOSITORY, 1, COMMENT_BODY)

    assert len(user_requests) == 1
