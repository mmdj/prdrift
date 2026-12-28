import base64
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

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
    UnusableFileError,
)
from prdrift.application.publisher import Publisher, PullRequestComment
from prdrift.domain.diff import PullRequestFiles
from prdrift.domain.pull_request_comment import (
    PULL_REQUEST_COMMENT_MARKER,
    make_result_fingerprint,
)

FIXTURES_DIR = Path(__file__).parents[1] / "fixtures" / "github"
REPOSITORY = "octo-sandbox/shop"
PULL_REQUEST_PATH = f"/repos/{REPOSITORY}/pulls/1"
COMMENTS_PATH = f"/repos/{REPOSITORY}/issues/1/comments"
# Looks like a real fine-grained token, so a leak into a message would be easy to spot.
TOKEN = "github_pat_TEST0000000000000000000000_secret"
BOT_LOGIN = "prdrift-bot"
COMMENT_BODY = f"{PULL_REQUEST_COMMENT_MARKER}\n### PRDrift: PRD check\nNew text."
OLD_COMMENT_BODY = f"{PULL_REQUEST_COMMENT_MARKER}\n### PRDrift: PRD check\nOld text."


def read_fixture_json(name: str) -> Any:
    """Return a recorded-shape GitHub answer from tests/fixtures/github."""
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def read_fixture_text(name: str) -> str:
    """Return a text fixture, such as the diff."""
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def make_client(handler: Callable[[httpx.Request], httpx.Response]) -> GitHubClient:
    """Return a GitHubClient whose requests go to handler instead of the network."""
    return GitHubClient(TOKEN, transport=httpx.MockTransport(handler))


def make_comment(comment_id: int, login: str, body: str) -> dict[str, Any]:
    """Return one item of an issue's comment list, as GitHub sends it."""
    return {
        "id": comment_id,
        "node_id": f"IC_{comment_id}",
        "html_url": f"https://github.com/{REPOSITORY}/pull/1#issuecomment-{comment_id}",
        "user": {"login": login, "type": "User"},
        "body": body,
    }


def make_file(number: int) -> dict[str, Any]:
    """Return one item of the PR files list."""
    return {"filename": f"src/file_{number}.py", "status": "modified", "patch": "@@ -1 +1 @@"}


class PullRequestServer:
    """An httpx handler that serves the PR JSON, its diff and its files, and records requests.

    A class, not a function with attributes: mypy then knows that a test may read requests.
    """

    def __init__(
        self,
        files_handler: Callable[[httpx.Request], httpx.Response] | None = None,
        diff_response: httpx.Response | None = None,
    ) -> None:
        self.files_handler = files_handler
        self.diff_response = diff_response
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == PULL_REQUEST_PATH:
            if request.headers["accept"] == github.DIFF_MEDIA_TYPE:
                if self.diff_response is not None:
                    return self.diff_response
                return httpx.Response(200, text=read_fixture_text("pull_request.diff"))
            return httpx.Response(200, json=read_fixture_json("pull_request.json"))
        if request.url.path == f"{PULL_REQUEST_PATH}/files":
            if self.files_handler is not None:
                return self.files_handler(request)
            return httpx.Response(200, json=read_fixture_json("files_page.json"))
        return httpx.Response(404, json={"message": "Not Found"})


def serve_file_pages(
    total_files: int, requested_pages: list[int]
) -> Callable[[httpx.Request], httpx.Response]:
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


class CommentServer:
    """An httpx handler for /user, the comment list, comment writes and GraphQL minimize.

    It records POST and PATCH bodies in sent, the node ids it minimized in minimized, and every
    GET of the comment list in read_paths. A PATCH of an id in missing_comment_ids answers 404,
    as for a comment someone deleted; graphql_response replaces the successful minimize answer.
    """

    def __init__(
        self,
        comment_pages: list[list[dict[str, Any]]],
        missing_comment_ids: set[int] | None = None,
        graphql_response: httpx.Response | None = None,
    ) -> None:
        self.comment_pages = comment_pages
        self.missing_comment_ids = missing_comment_ids or set()
        self.graphql_response = graphql_response
        self.sent: list[tuple[str, str, dict[str, Any]]] = []
        self.minimized: list[str] = []
        self.read_paths: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/user":
            return httpx.Response(200, json={"login": BOT_LOGIN, "id": 42})
        if request.method == "GET" and request.url.path == COMMENTS_PATH:
            self.read_paths.append(request.url.path)
            assert request.url.params["per_page"] == "100"
            page = int(request.url.params["page"])
            if page > len(self.comment_pages):
                return httpx.Response(200, json=[])
            return httpx.Response(200, json=self.comment_pages[page - 1])
        if request.url.path == "/graphql":
            if self.graphql_response is not None:
                return self.graphql_response
            self.minimized.append(json.loads(request.content)["variables"]["id"])
            answer = {"minimizeComment": {"minimizedComment": {"isMinimized": True}}}
            return httpx.Response(200, json={"data": answer})
        if request.method in ("POST", "PATCH"):
            comment_id = request.url.path.rpartition("/")[2]
            if request.method == "PATCH" and int(comment_id) in self.missing_comment_ids:
                return httpx.Response(404, json={"message": "Not Found"})
            body = json.loads(request.content)
            self.sent.append((request.method, request.url.path, body))
            answer_id = 999 if request.method == "POST" else int(comment_id)
            return httpx.Response(
                201 if request.method == "POST" else 200,
                json=make_comment(answer_id, BOT_LOGIN, body["body"]),
            )
        return httpx.Response(404, json={"message": "Not Found"})


def test_the_client_implements_both_ports():
    assert DiffSource in GitHubClient.__mro__
    assert Publisher in GitHubClient.__mro__


def test_diff_and_files_are_read_into_a_code_change():
    handler = PullRequestServer()
    with make_client(handler) as client:
        code_change = client.get_pull_request_change(REPOSITORY, 1)

    assert code_change.base_ref == "main"
    assert code_change.head_ref == "case2-missing-cap"
    assert code_change.head_sha == "bb75076e0f3a6c1d2b4e5f60718293a4b5c6d7e8"
    # A file without a patch (the binary logo) is still a changed file.
    assert code_change.changed_files == ("pricing.py", "assets/logo.png")
    assert code_change.diff == read_fixture_text("pull_request.diff")


def test_requests_carry_the_token_and_ask_for_the_diff_format():
    handler = PullRequestServer()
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
    handler = PullRequestServer(files_handler=serve_file_pages(250, requested_pages))
    with make_client(handler) as client:
        code_change = client.get_pull_request_change(REPOSITORY, 1)

    assert len(code_change.changed_files) == 250
    assert requested_pages == [1, 2, 3]


def test_a_full_last_page_needs_one_more_empty_page():
    requested_pages: list[int] = []
    handler = PullRequestServer(files_handler=serve_file_pages(100, requested_pages))
    with make_client(handler) as client:
        code_change = client.get_pull_request_change(REPOSITORY, 1)

    assert len(code_change.changed_files) == 100
    assert requested_pages == [1, 2]


def test_files_stop_at_3000_even_if_pages_go_on():
    requested_pages: list[int] = []
    handler = PullRequestServer(files_handler=serve_file_pages(5000, requested_pages))
    with make_client(handler) as client:
        code_change = client.get_pull_request_change(REPOSITORY, 1)

    assert len(code_change.changed_files) == 3000
    assert requested_pages == list(range(1, 31))


def test_diff_too_large_raises_a_clear_error():
    handler = PullRequestServer(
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

    retry_at = error_info.value.retry_at
    assert retry_at is not None
    seconds_to_wait = (retry_at - before).total_seconds()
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


@pytest.mark.parametrize(
    "repository", ["octo-sandbox", "owner/..", "owner/repo/../x", "a b/c", "owner/repo\n"]
)
def test_a_bad_repository_name_is_refused_before_any_request(repository):
    handler = PullRequestServer()
    with make_client(handler) as client, pytest.raises(ValueError, match="owner/repo"):
        client.get_pull_request_change(repository, 1)

    assert handler.requests == []


@pytest.mark.parametrize("number", [0, -1, True])
def test_a_bad_pull_request_number_is_refused(number):
    with make_client(PullRequestServer()) as client, pytest.raises(ValueError, match="PR number"):
        client.get_pull_request_change(REPOSITORY, number)


def test_an_empty_token_is_refused():
    with pytest.raises(ValueError, match="PRDRIFT_GITHUB_TOKEN"):
        GitHubClient("")


def publish(client: GitHubClient, stored_comment=None, body=COMMENT_BODY, fingerprint=None):
    """Publish body on PR 1 with its own fingerprint unless another one is given."""
    if fingerprint is None:
        fingerprint = make_result_fingerprint(body)
    return client.publish_pull_request_comment(
        REPOSITORY, 1, body, result_fingerprint=fingerprint, stored_comment=stored_comment
    )


def make_stored_comment(comment_id=555, body=OLD_COMMENT_BODY) -> PullRequestComment:
    """Return a stored comment of ours that shows the result of body."""
    return PullRequestComment(
        comment_id=comment_id,
        node_id=f"IC_{comment_id}",
        result_fingerprint=make_result_fingerprint(body),
    )


def make_many_comments(count: int, last_comment=None) -> list[list[dict]]:
    """Return count comments by people in pages of 100, with last_comment as the very last one."""
    comments = [make_comment(number, "octo-author", "chat") for number in range(count)]
    if last_comment is not None:
        comments[-1] = last_comment
    return [comments[start : start + 100] for start in range(0, count, 100)]


def test_a_comment_is_created_when_no_marker_is_found():
    handler = CommentServer([[make_comment(1, "octo-author", "Looks good")]])
    with make_client(handler) as client:
        published_comment = publish(client)

    assert handler.sent == [("POST", COMMENTS_PATH, {"body": COMMENT_BODY})]
    assert published_comment == PullRequestComment(
        comment_id=999,
        node_id="IC_999",
        result_fingerprint=make_result_fingerprint(COMMENT_BODY),
    )


def test_a_stored_comment_with_the_same_result_is_updated_without_reading_the_list():
    # 3001 comments with ours last: the search would stop before ours, the stored id does not.
    our_comment = make_comment(555, BOT_LOGIN, OLD_COMMENT_BODY)
    handler = CommentServer(make_many_comments(3001, last_comment=our_comment))
    with make_client(handler) as client:
        stored_comment = make_stored_comment(555, body=COMMENT_BODY)
        published_comment = publish(client, stored_comment)

    assert handler.sent == [
        ("PATCH", f"/repos/{REPOSITORY}/issues/comments/555", {"body": COMMENT_BODY})
    ]
    assert handler.read_paths == []
    assert handler.minimized == []
    assert published_comment.comment_id == 555


def test_the_same_result_from_another_run_counts_as_the_same():
    first_run = f"{COMMENT_BODY}\n\n<sub>PRDrift · run `{'1' * 32}` · ollama/m · cost $0.0084</sub>"
    second_run = (
        f"{COMMENT_BODY}\n\n<sub>PRDrift · run `{'2' * 32}` · ollama/m · cost $0.0000</sub>"
    )
    handler = CommentServer([[]])
    with make_client(handler) as client:
        publish(client, make_stored_comment(555, body=first_run), body=second_run)

    assert [method for method, _, _ in handler.sent] == ["PATCH"]


def test_a_changed_result_minimizes_the_stored_comment_and_adds_a_new_one():
    handler = CommentServer([[]])
    with make_client(handler) as client:
        published_comment = publish(client, make_stored_comment(555))

    assert handler.minimized == ["IC_555"]
    assert handler.sent == [("POST", COMMENTS_PATH, {"body": COMMENT_BODY})]
    assert handler.read_paths == []
    # The new comment and the new fingerprint go back to the caller, who stores them.
    assert published_comment == PullRequestComment(
        comment_id=999,
        node_id="IC_999",
        result_fingerprint=make_result_fingerprint(COMMENT_BODY),
    )


def test_the_minimize_request_folds_the_comment_as_outdated():
    graphql_requests: list[dict] = []
    comments_handler = CommentServer([[]])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/graphql":
            graphql_requests.append(json.loads(request.content))
        return comments_handler(request)

    with make_client(handler) as client:
        publish(client, make_stored_comment(555))

    assert graphql_requests[0]["variables"] == {"id": "IC_555"}
    assert "minimizeComment" in graphql_requests[0]["query"]
    assert "classifier: OUTDATED" in graphql_requests[0]["query"]


@pytest.mark.parametrize(
    "graphql_response",
    [
        # GraphQL reports a refusal with HTTP 200 and an "errors" list.
        httpx.Response(
            200,
            json={
                "data": {"minimizeComment": None},
                "errors": [{"type": "FORBIDDEN", "message": "Resource not accessible"}],
            },
        ),
        httpx.Response(403, json={"message": "Resource not accessible by personal access token"}),
    ],
)
def test_a_failed_minimize_updates_the_comment_in_place(graphql_response, caplog):
    handler = CommentServer([[]], graphql_response=graphql_response)
    with make_client(handler) as client, caplog.at_level(logging.WARNING):
        published_comment = publish(client, make_stored_comment(555))

    # Never two visible comments: no POST, the old comment shows the new result.
    assert handler.sent == [
        ("PATCH", f"/repos/{REPOSITORY}/issues/comments/555", {"body": COMMENT_BODY})
    ]
    assert "could not minimize comment 555" in caplog.text
    assert published_comment.comment_id == 555
    assert published_comment.result_fingerprint == make_result_fingerprint(COMMENT_BODY)


def test_a_deleted_stored_comment_falls_back_to_the_search():
    found_comment = make_comment(777, BOT_LOGIN, COMMENT_BODY)
    handler = CommentServer([[found_comment]], missing_comment_ids={555})
    with make_client(handler) as client:
        published_comment = publish(client, make_stored_comment(555, body=COMMENT_BODY))

    # The PATCH of 555 got a 404 (not recorded), then the search found 777 with the same result.
    assert handler.read_paths == [COMMENTS_PATH]
    assert handler.sent == [
        ("PATCH", f"/repos/{REPOSITORY}/issues/comments/777", {"body": COMMENT_BODY})
    ]
    assert published_comment.comment_id == 777


def test_a_deleted_stored_comment_with_a_changed_result_gives_no_minimize_warning(caplog):
    # GitHub cannot minimize a deleted comment either (NOT_FOUND, as checked on GitHub): that is
    # not a token problem, so no warning; the search finds nothing and one new comment is added.
    not_found = httpx.Response(
        200,
        json={
            "data": {"minimizeComment": None},
            "errors": [{"type": "NOT_FOUND", "message": "Could not resolve to a node"}],
        },
    )
    handler = CommentServer([[]], missing_comment_ids={555}, graphql_response=not_found)
    with make_client(handler) as client, caplog.at_level(logging.INFO):
        published_comment = publish(client, make_stored_comment(555))

    assert "could not minimize" not in caplog.text
    assert "stored comment 555 is gone" in caplog.text
    assert handler.read_paths == [COMMENTS_PATH]
    assert handler.sent == [("POST", COMMENTS_PATH, {"body": COMMENT_BODY})]
    assert published_comment.comment_id == 999


def test_the_search_takes_the_newest_own_comment():
    first_page = [make_comment(number, "octo-author", "chat") for number in range(100)]
    first_page[10] = make_comment(100, BOT_LOGIN, OLD_COMMENT_BODY)
    second_page = [make_comment(200, BOT_LOGIN, COMMENT_BODY)]
    handler = CommentServer([first_page, second_page])
    with make_client(handler) as client:
        published_comment = publish(client)

    # The newest one shows the same result: one PATCH of it, the older one is left as it is.
    assert handler.sent == [
        ("PATCH", f"/repos/{REPOSITORY}/issues/comments/200", {"body": COMMENT_BODY})
    ]
    assert published_comment.comment_id == 200


def test_a_found_comment_with_an_older_result_is_minimized():
    handler = CommentServer([[make_comment(555, BOT_LOGIN, OLD_COMMENT_BODY)]])
    with make_client(handler) as client:
        publish(client)

    assert handler.minimized == ["IC_555"]
    assert handler.sent == [("POST", COMMENTS_PATH, {"body": COMMENT_BODY})]


@pytest.mark.parametrize("comment_count", [3000, 3001])
def test_a_search_that_hits_the_limit_without_the_marker_publishes_nothing(comment_count):
    # With 3001 comments ours is the 3001st, past the limit: without a stored id it is not found,
    # and a new comment would be a second one on every run.
    our_comment = make_comment(555, BOT_LOGIN, OLD_COMMENT_BODY)
    pages = make_many_comments(comment_count, last_comment=our_comment)
    if comment_count == 3000:
        pages = make_many_comments(comment_count)
    handler = CommentServer(pages)
    with make_client(handler) as client, pytest.raises(CodeHostError, match="nothing is published"):
        publish(client)

    assert handler.sent == []


def test_a_list_that_ends_before_the_limit_without_the_marker_gets_a_new_comment():
    # 2999 comments: the last page is short, so the whole list was read and ours is not there.
    handler = CommentServer(make_many_comments(2999))
    with make_client(handler) as client:
        published_comment = publish(client)

    assert handler.sent == [("POST", COMMENTS_PATH, {"body": COMMENT_BODY})]
    assert published_comment.comment_id == 999


def test_a_comment_by_another_user_with_the_marker_is_not_touched():
    copied_marker = make_comment(7, "octo-author", f"{PULL_REQUEST_COMMENT_MARKER}\nMy own text.")
    handler = CommentServer([[copied_marker]])
    with make_client(handler) as client:
        publish(client)

    # A new comment of ours; comment 7 is never sent a PATCH.
    assert handler.sent == [("POST", COMMENTS_PATH, {"body": COMMENT_BODY})]


def test_a_body_without_the_marker_is_refused():
    handler = CommentServer([[]])
    with make_client(handler) as client, pytest.raises(ValueError, match="prdrift"):
        publish(client, body="No marker here.")

    assert handler.sent == []


def test_the_own_login_is_asked_once_for_two_comments():
    user_requests: list[httpx.Request] = []
    comments_handler = CommentServer([[]])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/user":
            user_requests.append(request)
        return comments_handler(request)

    with make_client(handler) as client:
        publish(client)
        publish(client)

    assert len(user_requests) == 1


FILE_PATH = f"/repos/{REPOSITORY}/contents/.prdrift.yml"
BASE_SHA = "b" * 40


def make_file_answer(text: bytes, **fields) -> dict:
    """Return a Contents API answer for one file, with GitHub's line-wrapped base64."""
    encoded = base64.encodebytes(text).decode("ascii")
    return {"type": "file", "size": len(text), "encoding": "base64", "content": encoded} | fields


def client_answering_file(answer: object, status_code: int = 200) -> GitHubClient:
    """Return a client that answers every request with the given JSON."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json=answer)

    return make_client(handler)


def test_get_file_text_asks_for_the_path_at_the_ref():
    seen_requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        return httpx.Response(200, json=make_file_answer(b"version: 1\n"))

    assert (
        make_client(handler).get_file_text(REPOSITORY, ".prdrift.yml", BASE_SHA) == "version: 1\n"
    )
    assert seen_requests[0].url.path == FILE_PATH
    assert seen_requests[0].url.params["ref"] == BASE_SHA


def test_get_file_text_decodes_unicode_and_drops_a_byte_order_mark():
    answer = make_file_answer("\ufeffname: \u05d0\u05d1\n".encode())

    text = client_answering_file(answer).get_file_text(REPOSITORY, "a.yml", BASE_SHA)

    assert text == "name: \u05d0\u05d1\n"


def test_get_file_text_of_an_empty_file_is_an_empty_string():
    answer = {"type": "file", "size": 0, "encoding": "base64", "content": ""}

    assert client_answering_file(answer).get_file_text(REPOSITORY, "a.yml", BASE_SHA) == ""


def test_get_file_text_keeps_folders_and_encodes_special_characters_in_the_path():
    seen_paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.raw_path)
        return httpx.Response(200, json=make_file_answer(b"x"))

    make_client(handler).get_file_text(REPOSITORY, "docs/my prd#1?.md", BASE_SHA)

    assert (
        seen_paths[0].split(b"?")[0]
        == f"/repos/{REPOSITORY}/contents/docs/my%20prd%231%3F.md".encode()
    )


def test_get_file_text_of_a_missing_file_is_none():
    client = client_answering_file({"message": "Not Found"}, status_code=404)

    assert client.get_file_text(REPOSITORY, ".prdrift.yml", BASE_SHA) is None


def test_a_file_at_the_size_limit_is_read():
    answer = make_file_answer(b"x", size=github.MAX_FILE_BYTES)

    assert client_answering_file(answer).get_file_text(REPOSITORY, "a.md", BASE_SHA) == "x"


def test_a_file_over_the_size_limit_is_a_clear_error():
    answer = {"type": "file", "size": github.MAX_FILE_BYTES + 1, "encoding": "none", "content": ""}

    with pytest.raises(UnusableFileError, match=r"big\.md in .*1000001 bytes, more than"):
        client_answering_file(answer).get_file_text(REPOSITORY, "big.md", BASE_SHA)


@pytest.mark.parametrize(
    "answer",
    [[{"type": "file", "name": "a.md"}], {"type": "dir"}, {"type": "symlink", "target": "b.md"}],
    ids=["folder", "dir type", "symlink"],
)
def test_something_that_is_not_a_file_is_an_unusable_file(answer):
    with pytest.raises(UnusableFileError, match="is not a file"):
        client_answering_file(answer).get_file_text(REPOSITORY, "a.md", BASE_SHA)


@pytest.mark.parametrize(
    ("answer", "expected_problem"),
    [
        ({"type": "file", "size": 5, "encoding": "none", "content": ""}, "no base64"),
        ({"type": "file", "size": 5, "encoding": "base64", "content": "abc"}, "broken base64"),
    ],
    ids=["no base64", "broken base64"],
)
def test_a_broken_github_answer_is_not_blamed_on_the_file(answer, expected_problem):
    # GitHub's fault, not the repository's: it must not turn into a PR comment.
    with pytest.raises(CodeHostError, match=expected_problem) as error_info:
        client_answering_file(answer).get_file_text(REPOSITORY, "a.md", BASE_SHA)
    assert not isinstance(error_info.value, UnusableFileError)


def test_a_file_that_is_not_utf8_is_a_clear_error():
    answer = make_file_answer(b"\xff\xfe\x00")

    with pytest.raises(UnusableFileError, match="not UTF-8 text"):
        client_answering_file(answer).get_file_text(REPOSITORY, "a.bin", BASE_SHA)


def test_get_file_text_still_reports_other_errors():
    client = client_answering_file({"message": "Bad credentials"}, status_code=401)

    with pytest.raises(CodeHostSetupError):
        client.get_file_text(REPOSITORY, "a.md", BASE_SHA)


def test_a_404_stays_an_error_on_other_requests():
    client = client_answering_file({"message": "Not Found"}, status_code=404)

    with pytest.raises(CodeHostSetupError):
        client.get_pull_request_change(REPOSITORY, 1)


@pytest.mark.parametrize(
    ("repository", "path", "ref"),
    [
        ("not-a-repository", "a.md", BASE_SHA),
        (REPOSITORY, "a.md", "  "),
    ],
)
def test_bad_arguments_send_no_request(repository, path, ref):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request may be sent")

    with pytest.raises(ValueError):
        make_client(handler).get_file_text(repository, path, ref)


@pytest.mark.parametrize(
    "path", ["a:notes.py", "src/a\\b.py", "../secrets", "/etc/passwd", "", "docs/"]
)
def test_a_path_we_do_not_read_is_an_unusable_file_and_sends_no_request(path):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request may be sent")

    with pytest.raises(UnusableFileError, match=f"the path of a file in {REPOSITORY} must"):
        make_client(handler).get_file_text(REPOSITORY, path, BASE_SHA)


def test_get_file_text_encodes_a_hebrew_path():
    seen_paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.raw_path)
        return httpx.Response(200, json=make_file_answer(b"x"))

    make_client(handler).get_file_text(REPOSITORY, "docs/\u05d0.md", BASE_SHA)

    assert seen_paths[0].split(b"?")[0] == f"/repos/{REPOSITORY}/contents/docs/%D7%90.md".encode()


def test_a_missing_file_is_logged_with_its_path_and_ref(caplog):
    client = client_answering_file({"message": "Not Found"}, status_code=404)

    with caplog.at_level(logging.INFO, logger="prdrift.adapters.vcs.github"):
        client.get_file_text(REPOSITORY, ".prdrift.yml", BASE_SHA)

    assert f".prdrift.yml in {REPOSITORY}: GitHub answered 404 at {BASE_SHA}" in caplog.text
    assert TOKEN not in caplog.text


def test_head_sha_is_read_from_the_pull_request_json_only():
    handler = PullRequestServer()
    expected_head_sha = read_fixture_json("pull_request.json")["head"]["sha"]

    with make_client(handler) as client:
        head_sha = client.get_pull_request_head_sha(REPOSITORY, 1)

    assert head_sha == expected_head_sha
    # One cheap request before publishing: no diff and no file list.
    assert len(handler.requests) == 1
    assert handler.requests[0].headers["accept"] == github.JSON_MEDIA_TYPE


def test_refs_are_read_from_the_pull_request_json_only():
    handler = PullRequestServer()
    pull_request = read_fixture_json("pull_request.json")

    with make_client(handler) as client:
        refs = client.get_pull_request_refs(REPOSITORY, 1)

    assert refs.base_ref == pull_request["base"]["ref"]
    assert refs.head_ref == pull_request["head"]["ref"]
    assert refs.head_sha == pull_request["head"]["sha"]
    # Never the diff: a PR too large for one diff still gives its refs.
    assert len(handler.requests) == 1
    assert handler.requests[0].headers["accept"] == github.JSON_MEDIA_TYPE


def test_head_sha_that_is_not_text_is_a_clear_error() -> None:
    # A proxy or a changed API could send null; the caller compares the SHA as text.
    pull_request = read_fixture_json("pull_request.json")
    pull_request["head"]["sha"] = None

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=pull_request)

    with make_client(handler) as client, pytest.raises(CodeHostError, match="no head commit"):
        client.get_pull_request_head_sha(REPOSITORY, 1)


@pytest.mark.parametrize(
    ("branch", "expected_path_end"),
    [
        # "heads/" in the address: a tag named "main" cannot answer instead of the branch.
        ("main", b"/git/ref/heads/main"),
        ("release/2.0", b"/git/ref/heads/release/2.0"),
        ("fix#12", b"/git/ref/heads/fix%2312"),
        ("caf\u00e9", b"/git/ref/heads/caf%C3%A9"),
    ],
)
def test_branch_head_is_asked_by_the_full_name_of_the_branch(
    branch: str, expected_path_end: bytes
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"object": {"type": "commit", "sha": "c" * 40}})

    with make_client(handler) as client:
        head_sha = client.get_branch_head_sha(REPOSITORY, branch)

    assert head_sha == "c" * 40
    [request] = requests
    assert request.url.raw_path == f"/repos/{REPOSITORY}".encode() + expected_path_end


def test_a_branch_that_github_does_not_find_is_an_error() -> None:
    with (
        make_client(PullRequestServer()) as client,
        pytest.raises(CodeHostSetupError, match="branch main in octo-sandbox/shop not found"),
    ):
        client.get_branch_head_sha(REPOSITORY, "main")


@pytest.mark.parametrize("answer", [{}, [], {"object": None}, {"object": {"sha": None}}])
def test_a_branch_answer_without_a_commit_is_a_clear_error(answer: object) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=answer)

    with make_client(handler) as client, pytest.raises(CodeHostError, match="no commit for"):
        client.get_branch_head_sha(REPOSITORY, "main")


def test_an_empty_branch_name_is_refused_before_any_request() -> None:
    handler = PullRequestServer()

    with make_client(handler) as client, pytest.raises(ValueError, match="branch"):
        client.get_branch_head_sha(REPOSITORY, " ")

    assert handler.requests == []


def serve_listed_files(
    file_pages: list[list[dict[str, Any]]], changed_file_count: Any
) -> Callable[[httpx.Request], httpx.Response]:
    """Return a handler with a PR that says it changed changed_file_count files, and its pages."""
    pull_request = read_fixture_json("pull_request.json")
    pull_request["changed_files"] = changed_file_count

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == PULL_REQUEST_PATH:
            return httpx.Response(200, json=pull_request)
        if request.url.path == f"{PULL_REQUEST_PATH}/files":
            page = int(request.url.params["page"])
            if page > len(file_pages):
                return httpx.Response(200, json=[])
            return httpx.Response(200, json=file_pages[page - 1])
        return httpx.Response(404, json={"message": "Not Found"})

    return handler


def list_files(
    file_infos: list[dict[str, Any]], changed_file_count: int | None = None
) -> PullRequestFiles:
    """Serve file_infos as one page and return what the client lists."""
    if changed_file_count is None:
        changed_file_count = len(file_infos)
    handler = serve_listed_files([file_infos], changed_file_count)
    with make_client(handler) as client:
        return client.list_pull_request_files(REPOSITORY, 1)


def test_listed_files_carry_their_patch_and_changed_lines():
    handler = PullRequestServer()
    with make_client(handler) as client:
        listed = client.list_pull_request_files(REPOSITORY, 1)

    code_file, logo = listed.changed_files
    assert code_file.path == "pricing.py"
    assert code_file.change_kind == "modified"
    assert code_file.patch is not None
    assert code_file.patch.startswith("@@ -1,4 +1,8 @@")
    assert code_file.changed_line_ranges == ((4, 7),)
    # No patch and no changed line on an added file: GitHub's way to show a binary file.
    assert logo.path == "assets/logo.png"
    assert logo.is_binary
    assert logo.patch is None
    # The file list is read without asking for the diff, so a 406 cannot stop it.
    accept_headers = {request.headers["accept"] for request in handler.requests}
    assert accept_headers == {github.JSON_MEDIA_TYPE}


def test_listed_files_are_read_over_three_pages():
    pages = [[make_file(number) for number in range(first, first + 100)] for first in (0, 100)]
    pages.append([make_file(number) for number in range(200, 250)])
    handler = serve_listed_files(pages, 250)
    with make_client(handler) as client:
        listed = client.list_pull_request_files(REPOSITORY, 1)

    assert [changed_file.path for changed_file in listed.changed_files] == [
        f"src/file_{number}.py" for number in range(250)
    ]
    assert listed.total_file_count == 250


@pytest.mark.parametrize(("changed_file_count", "expected_total"), [(3000, 3000), (3500, 3500)])
def test_a_list_cut_at_3000_keeps_the_count_of_the_rest(changed_file_count, expected_total, caplog):
    requested_pages: list[int] = []
    files_handler = serve_file_pages(5000, requested_pages)
    pull_request = read_fixture_json("pull_request.json")
    pull_request["changed_files"] = changed_file_count

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == PULL_REQUEST_PATH:
            return httpx.Response(200, json=pull_request)
        return files_handler(request)

    with (
        caplog.at_level(logging.WARNING, logger="prdrift.adapters.vcs.github"),
        make_client(handler) as client,
    ):
        listed = client.list_pull_request_files(REPOSITORY, 1)

    assert len(listed.changed_files) == 3000
    assert listed.total_file_count == expected_total
    assert requested_pages == list(range(1, 31))
    cut_warning = f"GitHub listed 3000 of {changed_file_count} changed files"
    # The warning is there only when files were really left out.
    assert (cut_warning in caplog.text) == (changed_file_count > 3000)


def test_an_added_empty_file_is_read_in_full_not_called_binary():
    # GitHub sends no patch and no changed line for an empty file, like for a binary one.
    empty_file = {
        "filename": "pkg/__init__.py",
        "status": "added",
        "changes": 0,
        "sha": github.EMPTY_FILE_SHA,
    }

    [changed_file] = list_files([empty_file]).changed_files

    assert changed_file.patch == ""
    assert not changed_file.is_binary
    assert changed_file.change_kind == "added"


def test_an_added_file_without_patch_and_another_sha_is_binary():
    image = {"filename": "assets/photo", "status": "added", "changes": 0, "sha": "a1b2c3"}

    [changed_file] = list_files([image]).changed_files

    assert changed_file.is_binary
    assert changed_file.patch is None


def test_a_copied_file_has_no_previous_path():
    # The source of a copy still exists; previous_path is only for the path before a rename.
    copied_file = {
        "filename": "src/copy.py",
        "previous_filename": "src/original.py",
        "status": "copied",
        "patch": "@@ -1 +1 @@\n-a\n+b",
    }

    [changed_file] = list_files([copied_file]).changed_files

    assert changed_file.change_kind == "added"
    assert changed_file.previous_path is None


def test_a_large_text_file_without_patch_is_not_called_binary():
    large_file = {"filename": "src/table.py", "status": "modified", "changes": 40000}

    [changed_file] = list_files([large_file]).changed_files

    assert changed_file.patch is None
    assert not changed_file.is_binary


@pytest.mark.parametrize("status", ["renamed", "changed"])
def test_a_rename_or_mode_change_without_changes_is_read_in_full(status):
    file_info = {
        "filename": "src/new name.py",
        "previous_filename": "src/old name.py",
        "status": status,
        "changes": 0,
    }

    [changed_file] = list_files([file_info]).changed_files

    assert changed_file.patch == ""
    assert not changed_file.is_binary
    assert changed_file.changed_line_ranges == ()


def test_statuses_map_to_git_change_kinds():
    statuses = ["added", "removed", "modified", "renamed", "copied", "changed", "something_new"]
    file_infos = [
        {"filename": f"src/{status}.py", "status": status, "patch": "@@ -1 +1 @@\n+x = 1"}
        for status in statuses
    ]

    listed = list_files(file_infos)

    assert [changed_file.change_kind for changed_file in listed.changed_files] == [
        "added",
        "deleted",
        "modified",
        "renamed",
        "added",
        "modified",
        "modified",
    ]


def test_unicode_and_spaces_in_listed_paths_stay_as_they_are():
    file_info = {
        "filename": "docs/ガイド del usuario.md",
        "previous_filename": "docs/old guide.md",
        "status": "renamed",
        "patch": "@@ -1 +1 @@\n-a\n+b",
    }

    [changed_file] = list_files([file_info]).changed_files

    assert changed_file.path == "docs/ガイド del usuario.md"
    assert changed_file.previous_path == "docs/old guide.md"


def test_a_listed_file_without_a_name_is_an_error():
    with pytest.raises(CodeHostError, match="without a name"):
        list_files([{"status": "modified", "patch": "@@ -1 +1 @@"}])


@pytest.mark.parametrize("changed_file_count", ["many", None, True, 0])
def test_a_strange_or_low_file_count_falls_back_to_the_listed_files(changed_file_count):
    handler = serve_listed_files([[make_file(1), make_file(2)]], changed_file_count)
    with make_client(handler) as client:
        listed = client.list_pull_request_files(REPOSITORY, 1)

    assert listed.total_file_count == 2


def test_bad_arguments_are_refused_before_any_request():
    with make_client(PullRequestServer()) as client:
        with pytest.raises(ValueError):
            client.list_pull_request_files("not a repository", 1)
        with pytest.raises(ValueError):
            client.list_pull_request_files(REPOSITORY, 0)
