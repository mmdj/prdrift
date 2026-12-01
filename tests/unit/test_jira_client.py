"""The Jira adapter against a fake Jira (httpx.MockTransport); the real Jira is never called."""

import base64
import logging

import httpx
import pytest
from pydantic import SecretStr

from prdrift.adapters.trackers import jira
from prdrift.adapters.trackers.jira import JiraClient, read_jira_task
from prdrift.application.task_documents import TaskNotFoundError, TrackerError
from prdrift.config import JiraSettings

BASE_URL = "https://example.atlassian.net"
EMAIL = "owner@example.com"
TOKEN = "secret-jira-token-123"
DESCRIPTION = {
    "type": "doc",
    "version": 1,
    "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Rule."}]}],
}


def make_client(handler) -> JiraClient:
    return JiraClient(BASE_URL, EMAIL, TOKEN, transport=httpx.MockTransport(handler))


def answer_with(status_code: int, body: object = None):
    """Return a handler that answers every request with this status and JSON body."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json=body)

    return handler


def test_reads_summary_and_description_with_basic_auth():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        body = {"key": "DRIFT-41", "fields": {"summary": "Title", "description": DESCRIPTION}}
        return httpx.Response(200, json=body)

    task = make_client(handler).read_task("DRIFT-41")

    assert task.key == "DRIFT-41"
    assert task.summary == "Title"
    assert task.description == DESCRIPTION
    request = requests[0]
    assert request.url.path == "/rest/api/3/issue/DRIFT-41"
    assert request.url.params["fields"] == "summary,description"
    expected_login = base64.b64encode(f"{EMAIL}:{TOKEN}".encode()).decode()
    assert request.headers["Authorization"] == f"Basic {expected_login}"


def test_null_description_becomes_none():
    body = {"fields": {"summary": "Title", "description": None}}

    task = make_client(answer_with(200, body)).read_task("DRIFT-41")

    assert task.description is None


@pytest.mark.parametrize(
    ("status_code", "expected_message"),
    [
        (
            401,
            (
                "Jira rejected the login (401): check PRDRIFT_JIRA_EMAIL and PRDRIFT_JIRA_API_TOKEN; "
                "the token may be wrong or expired"
            ),
        ),
        (404, "card DRIFT-41 not found in Jira (404), or the account cannot see it"),
        (403, "Jira refused access to card DRIFT-41 (403): check the account's access"),
        (503, "Jira failed on card DRIFT-41 (HTTP 503); try again later"),
        (400, "Jira answered HTTP 400 for card DRIFT-41"),
    ],
)
def test_error_status_gives_one_line_without_the_token(status_code, expected_message, caplog):
    client = make_client(answer_with(status_code, {"errorMessages": ["no"]}))

    with caplog.at_level(logging.DEBUG), pytest.raises(TrackerError) as error_info:
        client.read_task("DRIFT-41")

    assert str(error_info.value) == expected_message
    assert TOKEN not in caplog.text
    # Only "not found" is the PR's business (said in the PR); the others stay in the server log.
    assert isinstance(error_info.value, TaskNotFoundError) == (status_code == 404)


def test_timeout_gives_one_line(caplog):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with caplog.at_level(logging.DEBUG), pytest.raises(TrackerError) as error_info:
        make_client(handler).read_task("DRIFT-41")

    assert str(error_info.value) == (
        "Jira did not answer in 20 s for card DRIFT-41; try again later"
    )
    # "from None": no chained traceback that could carry the request.
    assert error_info.value.__cause__ is None
    assert TOKEN not in caplog.text


def test_unreachable_site_names_the_address_but_not_the_token():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot connect with {request.headers['Authorization']}")

    with pytest.raises(TrackerError) as error_info:
        make_client(handler).read_task("DRIFT-41")

    message = str(error_info.value)
    assert message == (
        f"cannot reach Jira at {BASE_URL} (ConnectError): check PRDRIFT_JIRA_BASE_URL and the "
        "network"
    )
    assert TOKEN not in message


def test_answer_that_is_not_json_gives_one_line():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>login</html>")

    with pytest.raises(TrackerError, match="Jira sent no JSON for card DRIFT-41"):
        make_client(handler).read_task("DRIFT-41")


def test_answer_without_fields_gives_one_line():
    with pytest.raises(TrackerError, match="Jira sent no fields for card DRIFT-41"):
        make_client(answer_with(200, {"key": "DRIFT-41"})).read_task("DRIFT-41")


def test_bad_key_is_refused_before_any_request():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request may be sent")

    with pytest.raises(ValueError, match="a Jira key looks like DRIFT-41"):
        make_client(handler).read_task("DRIFT-41/../../myself")


def test_client_needs_all_three_settings():
    with pytest.raises(ValueError, match="Jira needs PRDRIFT_JIRA_BASE_URL"):
        JiraClient(BASE_URL, EMAIL, "")


def test_read_jira_task_reads_one_card_and_closes_its_client(monkeypatch):
    clients = []

    def make_fake_client(base_url, email, api_token):
        body = {"key": "DRIFT-41", "fields": {"summary": "Title", "description": DESCRIPTION}}
        client = JiraClient(
            base_url, email, api_token, transport=httpx.MockTransport(answer_with(200, body))
        )
        clients.append(client)
        return client

    monkeypatch.setattr(jira, "JiraClient", make_fake_client)
    settings = JiraSettings(base_url=BASE_URL, email=EMAIL, api_token=SecretStr(TOKEN))

    task = read_jira_task(settings, "DRIFT-41")

    assert task.summary == "Title"
    assert clients[0].http_client.is_closed
