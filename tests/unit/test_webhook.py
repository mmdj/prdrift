import dataclasses
import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

from prdrift.application.ingest_webhook import (
    IssueCommentEvent,
    PullRequestEvent,
    verify_github_signature,
)
from prdrift.entrypoints.api import webhooks
from prdrift.entrypoints.api.app import app
from prdrift.entrypoints.api.dependencies import get_settings

WEBHOOK_URL = "/v1/webhooks/github"
TEST_SECRET = "test-webhook-secret"
DELIVERY_ID = "72d3162e-cc78-11e3-81ab-4c9367dc0958"


def use_webhook_secret(secret):
    # The real settings with only the webhook secret replaced; tests/conftest.py clears the
    # override after every test.
    settings = dataclasses.replace(get_settings(), github_webhook_secret=secret)
    app.dependency_overrides[get_settings] = lambda: settings


@pytest.fixture
def client():
    use_webhook_secret(TEST_SECRET)
    return TestClient(app)


def sign(body: bytes, secret: str = TEST_SECRET) -> str:
    # GitHub's formula, written here again: a test that used the function under test would
    # pass even if the function were wrong.
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def make_pull_request_payload(action="opened"):
    return {
        "action": action,
        "repository": {"full_name": "octo-org/shop", "private": True},
        "pull_request": {
            "number": 7,
            "title": "Add discounts",
            "draft": False,
            "head": {"sha": "a" * 40, "ref": "feature/discounts"},
            "base": {"sha": "b" * 40, "ref": "main"},
        },
        "sender": {"login": "octocat"},
    }


def make_comment_payload(is_on_pull_request=True):
    issue = {"number": 7, "title": "Add discounts"}
    if is_on_pull_request:
        issue["pull_request"] = {"url": "https://api.github.com/repos/octo-org/shop/pulls/7"}
    return {
        "action": "created",
        "repository": {"full_name": "octo-org/shop"},
        "issue": issue,
        "comment": {"body": "/drift check", "author_association": "MEMBER"},
    }


def post_delivery(client, event, payload=None, body=None, signature=None, send_signature=True):
    # signature=None signs the body correctly; send_signature=False sends no signature header.
    if body is None:
        body = json.dumps(payload).encode()
    headers = {"X-GitHub-Event": event, "X-GitHub-Delivery": DELIVERY_ID}
    if signature is None:
        signature = sign(body)
    if send_signature:
        headers["X-Hub-Signature-256"] = signature
    return client.post(WEBHOOK_URL, content=body, headers=headers)


@pytest.mark.parametrize("action", ["opened", "synchronize", "reopened", "ready_for_review"])
def test_signed_pull_request_delivery_is_accepted(client, action):
    response = post_delivery(client, "pull_request", make_pull_request_payload(action=action))

    assert response.status_code == 202
    assert response.json() == {"status": "accepted", "delivery_id": DELIVERY_ID}


def test_pull_request_event_reads_the_fields_we_use():
    payload = make_pull_request_payload()
    payload["pull_request"]["draft"] = True

    event = PullRequestEvent.model_validate(payload)

    assert event.repository.full_name == "octo-org/shop"
    assert event.pull_request.number == 7
    assert event.pull_request.head.sha == "a" * 40
    assert (event.pull_request.base.ref, event.pull_request.base.sha) == ("main", "b" * 40)
    # A typo in the field name would leave the default False and check every draft (PRD F-12).
    assert event.pull_request.draft is True


def test_issue_comment_event_reads_the_fields_we_use():
    event = IssueCommentEvent.model_validate(make_comment_payload())

    assert event.repository.full_name == "octo-org/shop"
    assert event.issue.number == 7
    assert event.issue.is_pull_request is True
    assert event.comment.body == "/drift check"
    assert event.comment.author_association == "MEMBER"


@pytest.mark.parametrize(
    "signature",
    [
        sign(b"another body"),
        sign(json.dumps(make_pull_request_payload()).encode(), secret="wrong-secret"),
        # The right hex digest without the "sha256=" prefix.
        sign(json.dumps(make_pull_request_payload()).encode()).removeprefix("sha256="),
        # Starlette reads header bytes as latin-1: a non-ASCII value must not crash the check.
        # Sent as bytes, because the test client accepts only ASCII in a str header.
        "sha256=é".encode("latin-1"),
    ],
    ids=["other body", "wrong secret", "no prefix", "non-ascii"],
)
def test_wrong_signature_is_401(client, signature):
    response = post_delivery(
        client, "pull_request", make_pull_request_payload(), signature=signature
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "invalid signature"}


def test_missing_signature_is_401_with_the_same_message(client):
    response = post_delivery(
        client, "pull_request", make_pull_request_payload(), send_signature=False
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "invalid signature"}


def test_signature_is_checked_before_the_body_is_parsed(client):
    # Parsed first, this body would give 400 and tell a stranger that our parser read it.
    response = post_delivery(client, "pull_request", body=b"not json", signature=sign(b"other"))

    assert response.status_code == 401


def test_no_secret_configured_is_503(client):
    use_webhook_secret(None)

    response = post_delivery(client, "pull_request", make_pull_request_payload())

    assert response.status_code == 503
    assert "PRDRIFT_GITHUB_WEBHOOK_SECRET" not in response.text


def test_ping_is_answered_with_pong(client):
    response = post_delivery(client, "ping", {"zen": "Keep it logically awesome.", "hook_id": 1})

    assert response.status_code == 202
    assert response.json() == {"status": "pong"}


def test_labeled_action_is_ignored(client):
    response = post_delivery(client, "pull_request", make_pull_request_payload(action="labeled"))

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "ignored"
    assert "labeled" in body["reason"]


def test_event_that_is_not_handled_is_ignored(client):
    response = post_delivery(client, "push", {"ref": "refs/heads/main"})

    assert response.status_code == 202
    assert response.json()["status"] == "ignored"


def test_comment_on_a_pull_request_is_accepted(client):
    response = post_delivery(client, "issue_comment", make_comment_payload())

    assert response.status_code == 202
    assert response.json()["status"] == "accepted"


def test_comment_on_a_plain_issue_is_ignored(client):
    response = post_delivery(
        client, "issue_comment", make_comment_payload(is_on_pull_request=False)
    )

    assert response.status_code == 202
    assert response.json() == {"status": "ignored", "reason": "comment is not on a pull request"}


@pytest.mark.parametrize("action", ["edited", "deleted"])
def test_edited_or_deleted_comment_is_ignored(client, action):
    payload = make_comment_payload()
    payload["action"] = action

    response = post_delivery(client, "issue_comment", payload)

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "ignored"
    assert action in body["reason"]


def test_openapi_page_lists_every_answer_of_the_webhook():
    responses = app.openapi()["paths"]["/v1/webhooks/github"]["post"]["responses"]

    assert set(responses) == {"202", "400", "401", "413", "503"}


@pytest.mark.parametrize("body", [b"not json at all", b"[1, 2, 3]", b"\xff\xfe"])
def test_signed_body_that_is_not_a_json_object_is_400(client, body):
    response = post_delivery(client, "pull_request", body=body)

    assert response.status_code == 400
    assert response.json() == {"detail": "body is not a JSON object"}


def test_signed_payload_without_the_fields_we_use_is_400(client):
    payload = make_pull_request_payload()
    del payload["pull_request"]["head"]

    response = post_delivery(client, "pull_request", payload)

    assert response.status_code == 400
    assert response.json() == {"detail": "pull_request payload does not match PullRequestEvent"}


def test_oversize_body_is_413_and_logged_with_the_delivery_id(client, caplog):
    body = b"x" * (webhooks.MAX_WEBHOOK_BODY_BYTES + 1)

    response = post_delivery(client, "pull_request", body=body)

    assert response.status_code == 413
    # The PR behind this delivery is not checked: the log is the only trace of why.
    assert f"webhook {DELIVERY_ID}: rejected a body over" in caplog.text


def test_body_of_exactly_the_limit_is_read(client):
    # The limit itself is allowed: the body reaches the JSON check, which fails on "x" * N.
    body = b"x" * webhooks.MAX_WEBHOOK_BODY_BYTES

    response = post_delivery(client, "pull_request", body=body)

    assert response.status_code == 400


@pytest.mark.parametrize("header", [None, "", "sha256=", "sha1=abc", "sha256=zz", "é"])
def test_verify_github_signature_returns_false_and_never_raises_on_a_bad_header(header):
    assert verify_github_signature(TEST_SECRET, b"{}", header) is False


def test_verify_github_signature_accepts_the_right_header():
    assert verify_github_signature(TEST_SECRET, b"{}", sign(b"{}")) is True
