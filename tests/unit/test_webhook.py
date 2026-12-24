import dataclasses
import hashlib
import hmac
import json
import logging
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from prdrift.adapters.storage.delivery_status import FinishedDeliveryStatus
from prdrift.adapters.storage.factory import DeliveryLog
from prdrift.application.ingest_webhook import verify_github_signature
from prdrift.application.run_history import PullRequestMerge, RunRecord
from prdrift.application.storage_errors import StorageWriteError
from prdrift.application.task_documents import TrackerTask
from prdrift.application.webhook_events import IssueCommentEvent, PullRequestEvent
from prdrift.domain.models import CodeChange
from prdrift.entrypoints.api import app as api_app_module
from prdrift.entrypoints.api import webhooks
from prdrift.entrypoints.api.app import app
from prdrift.entrypoints.api.dependencies import (
    get_delivery_log,
    get_github_client_factory,
    get_llm_client_factory,
    get_settings,
    get_tracker_task_reader,
    get_webhook_storage,
)
from tests.fakes import FakeGitHubClient, FakeLLMClient, UnusedRunHistory

WEBHOOK_URL = "/v1/webhooks/github"
TEST_SECRET = "test-webhook-secret"
TEST_TOKEN = "test-github-token"
DELIVERY_ID = "72d3162e-cc78-11e3-81ab-4c9367dc0958"
OTHER_DELIVERY_ID = "11111111-cc78-11e3-81ab-4c9367dc0958"
BASE_SHA = "b" * 40
CHECK_ANSWER = json.dumps(
    {
        "requirements": [{"text": "Rule.", "quote": "Rule.", "category": "functional"}],
        "statuses": [{"req_id": "REQ-001", "status": "MISSING", "reason": "Not there."}],
        "undocumented_behaviour": [],
    }
)


def use_settings(secret, token=TEST_TOKEN):
    # The real settings with the secrets replaced; tests/conftest.py clears the override after
    # every test.
    settings = dataclasses.replace(get_settings(), github_webhook_secret=secret, github_token=token)
    app.dependency_overrides[get_settings] = lambda: settings


@pytest.fixture
def github_client() -> FakeGitHubClient:
    # The route's background task reaches this fake instead of GitHub.
    fake_client = FakeGitHubClient(
        code_change=CodeChange(
            base_ref="main",
            head_ref="feature",
            head_sha="a" * 40,
            changed_files=("src/app.py",),
            diff=(
                "diff --git a/src/app.py b/src/app.py\n"
                "--- a/src/app.py\n"
                "+++ b/src/app.py\n"
                "@@ -0,0 +1 @@\n"
                "+print(1)\n"
            ),
        ),
        base_branch_head_sha=BASE_SHA,
        files={
            (".prdrift.yml", BASE_SHA): "documents:\n  - prd: docs/p.md\n    paths: ['src/**']\n",
            ("docs/p.md", BASE_SHA): "Rule.\n",
        },
    )
    app.dependency_overrides[get_github_client_factory] = lambda: lambda token: fake_client
    return fake_client


@pytest.fixture
def llm_client() -> FakeLLMClient:
    fake_client = FakeLLMClient(CHECK_ANSWER)
    app.dependency_overrides[get_llm_client_factory] = lambda: lambda provider, model: fake_client
    return fake_client


@pytest.fixture
def client(github_client: FakeGitHubClient, llm_client: FakeLLMClient) -> TestClient:
    use_settings(TEST_SECRET)
    return TestClient(app)


def sign(body: bytes, secret: str = TEST_SECRET) -> str:
    # GitHub's formula, written here again: a test that used the function under test would
    # pass even if the function were wrong.
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def make_pull_request_payload(action="opened"):
    return {
        "action": action,
        "repository": {"id": 1296269, "full_name": "octo-org/shop", "private": True},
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
        "repository": {"id": 1296269, "full_name": "octo-org/shop"},
        "issue": issue,
        "comment": {
            "body": "/drift check",
            "author_association": "MEMBER",
            "user": {"login": "octocat"},
        },
    }


def post_delivery(
    client,
    event,
    payload=None,
    body=None,
    signature=None,
    send_signature=True,
    delivery_id=DELIVERY_ID,
):
    # signature=None signs the body correctly; send_signature=False sends no signature header;
    # delivery_id=None sends no delivery id.
    if body is None:
        body = json.dumps(payload).encode()
    headers = {"X-GitHub-Event": event}
    if delivery_id is not None:
        headers["X-GitHub-Delivery"] = delivery_id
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
    assert event.pull_request.base.ref == "main"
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
    use_settings(None)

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


@pytest.mark.parametrize(
    "body",
    [
        "/drift approve current-task",
        "/drift approve pricing REQ-003",
        "/drift reject pricing REQ-006",
    ],
)
def test_decision_command_comment_is_accepted(client, body):
    # The route used to let only "/drift check" through, so a decision in a PR was dropped.
    payload = make_comment_payload()
    payload["comment"]["body"] = body

    response = post_delivery(client, "issue_comment", payload)

    assert response.status_code == 202
    assert response.json() == {"status": "accepted", "delivery_id": DELIVERY_ID}


def test_comment_that_is_not_the_command_is_ignored_and_not_recorded(client, github_client):
    payload = make_comment_payload()
    payload["comment"]["body"] = "Looks good to me."

    response = post_delivery(client, "issue_comment", payload)

    assert response.status_code == 202
    assert response.json() == {"status": "ignored", "reason": "comment is not a PRDrift command"}
    assert github_client.published == []
    settings = app.dependency_overrides[get_settings]()
    assert not (settings.data_dir / "webhook_deliveries.jsonl").exists()


@pytest.mark.parametrize("body", ["/drift check", "/drift approve pricing"])
@pytest.mark.parametrize("association", ["CONTRIBUTOR", "NONE"])
def test_command_from_a_stranger_starts_no_background_work(
    client, monkeypatch, caplog, body, association
):
    caplog.set_level(logging.INFO)
    started_runs = []
    monkeypatch.setattr(
        webhooks, "run_check_in_background", lambda *arguments: started_runs.append(arguments)
    )
    payload = make_comment_payload()
    payload["comment"]["body"] = body
    payload["comment"]["author_association"] = association

    response = post_delivery(client, "issue_comment", payload)

    assert response.status_code == 202
    assert response.json() == {
        "status": "ignored",
        "reason": f"comment author association {association!r} may not run a command",
    }
    assert started_runs == []
    assert f"skipped octo-org/shop#7: comment author association {association!r}" in caplog.text
    settings = app.dependency_overrides[get_settings]()
    assert not (settings.data_dir / "webhook_deliveries.jsonl").exists()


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


def test_branch_with_a_jira_key_is_checked_against_the_card_the_reader_gives(
    client, github_client, llm_client
):
    github_client.files[(".prdrift.yml", BASE_SHA)] = "jira:\n  project: DRIFT\n"
    github_client.code_change = github_client.code_change.model_copy(
        update={"head_ref": "DRIFT-41-rule"}
    )
    read_keys = []

    def read_tracker_task(key):
        read_keys.append(key)
        done_when = [
            {
                "type": "heading",
                "attrs": {"level": 2},
                "content": [{"type": "text", "text": "Done when"}],
            },
            {"type": "paragraph", "content": [{"type": "text", "text": "Rule."}]},
        ]
        return TrackerTask(
            key=key, summary="Rule", description={"type": "doc", "version": 1, "content": done_when}
        )

    app.dependency_overrides[get_tracker_task_reader] = lambda: read_tracker_task

    response = post_delivery(client, "pull_request", make_pull_request_payload())

    assert response.status_code == 202
    assert read_keys == ["DRIFT-41"]
    assert "#### Jira card: DRIFT-41" in github_client.published[0][2]


def test_accepted_delivery_runs_the_check_and_publishes_one_comment(
    client, github_client, llm_client
):
    response = post_delivery(client, "pull_request", make_pull_request_payload())

    assert response.status_code == 202
    assert response.json() == {"status": "accepted", "delivery_id": DELIVERY_ID}
    # TestClient waits for the background tasks, so the check has finished here.
    assert len(github_client.published) == 1
    assert github_client.published[0][:2] == ("octo-org/shop", 7)
    assert llm_client.call_count == 2
    assert github_client.is_closed


def test_repeated_delivery_answers_duplicate_and_runs_nothing(client, github_client, llm_client):
    post_delivery(client, "pull_request", make_pull_request_payload())
    calls_after_first_delivery = llm_client.call_count

    response = post_delivery(client, "pull_request", make_pull_request_payload())

    assert response.status_code == 202
    assert response.json() == {"status": "duplicate", "delivery_id": DELIVERY_ID}
    assert len(github_client.published) == 1
    assert llm_client.call_count == calls_after_first_delivery


def test_new_delivery_on_the_same_commit_is_served_from_the_cache(
    client, github_client, llm_client
):
    post_delivery(client, "pull_request", make_pull_request_payload())
    calls_after_first_delivery = llm_client.call_count

    response = post_delivery(
        client,
        "pull_request",
        make_pull_request_payload(action="reopened"),
        delivery_id=OTHER_DELIVERY_ID,
    )

    assert response.json()["status"] == "accepted"
    assert len(github_client.published) == 2
    assert llm_client.call_count == calls_after_first_delivery


def test_ignored_delivery_is_not_recorded(client):
    post_delivery(client, "pull_request", make_pull_request_payload(action="labeled"))

    settings = app.dependency_overrides[get_settings]()
    assert not (settings.data_dir / "webhook_deliveries.jsonl").exists()


def test_no_github_token_is_503_and_the_delivery_can_be_sent_again(client, github_client):
    use_settings(TEST_SECRET, token=None)

    response = post_delivery(client, "pull_request", make_pull_request_payload())

    assert response.status_code == 503
    assert TEST_TOKEN not in response.text
    assert github_client.published == []

    use_settings(TEST_SECRET)
    second_response = post_delivery(client, "pull_request", make_pull_request_payload())
    assert second_response.json()["status"] == "accepted"


def test_ping_needs_no_github_token(client):
    use_settings(TEST_SECRET, token=None)

    response = post_delivery(client, "ping", {"zen": "Keep it logically awesome."})

    assert response.json() == {"status": "pong"}


@pytest.mark.parametrize("delivery_id", [None, "", "x" * 101], ids=["none", "empty", "too long"])
def test_bad_delivery_id_is_400_and_runs_nothing(client, github_client, delivery_id):
    response = post_delivery(
        client, "pull_request", make_pull_request_payload(), delivery_id=delivery_id
    )

    assert response.status_code == 400
    assert github_client.published == []


def test_client_that_cannot_be_built_is_logged_and_the_answer_stays_202(client, caplog):
    def fail_to_build(provider, model):
        raise ValueError("no API key for this provider")

    app.dependency_overrides[get_llm_client_factory] = lambda: fail_to_build

    response = post_delivery(client, "pull_request", make_pull_request_payload())

    assert response.status_code == 202
    assert f"webhook {DELIVERY_ID}: run" in caplog.text
    assert "could not start" in caplog.text


@pytest.mark.parametrize("header", [None, "", "sha256=", "sha1=abc", "sha256=zz", "é"])
def test_verify_github_signature_returns_false_and_never_raises_on_a_bad_header(header):
    assert verify_github_signature(TEST_SECRET, b"{}", header) is False


def test_verify_github_signature_accepts_the_right_header():
    assert verify_github_signature(TEST_SECRET, b"{}", sign(b"{}")) is True


class RecordingDeliveryLog(DeliveryLog):
    """Stands in for the delivery log: keeps every call, says every delivery is new."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, str | None]] = []
        self.finished: list[tuple[str, str, FinishedDeliveryStatus]] = []
        self.refreshed: list[tuple[str, str]] = []
        self.clean_up_count = 0

    def remember_delivery(
        self, tenant_id: str, *, delivery_id: str, event: str, action: str | None
    ) -> bool:
        self.calls.append((tenant_id, delivery_id, event, action))
        return True

    def finish_delivery(
        self, tenant_id: str, *, delivery_id: str, status: FinishedDeliveryStatus
    ) -> None:
        self.finished.append((tenant_id, delivery_id, status))

    def refresh_delivery(self, tenant_id: str, *, delivery_id: str) -> None:
        self.refreshed.append((tenant_id, delivery_id))

    def delete_old_deliveries(self) -> int:
        self.clean_up_count += 1
        return 0


def test_delivery_is_recorded_with_its_tenant_event_and_action(client):
    delivery_log = RecordingDeliveryLog()
    app.dependency_overrides[get_delivery_log] = lambda: delivery_log

    post_delivery(client, "pull_request", make_pull_request_payload(action="synchronize"))

    assert delivery_log.calls == [("local", DELIVERY_ID, "pull_request", "synchronize")]


def test_finished_run_marks_its_delivery_done(client, github_client):
    delivery_log = RecordingDeliveryLog()
    app.dependency_overrides[get_delivery_log] = lambda: delivery_log

    post_delivery(client, "pull_request", make_pull_request_payload())

    assert len(github_client.published) == 1
    assert delivery_log.finished == [("local", DELIVERY_ID, "done")]


def test_run_that_fails_marks_its_delivery_failed_and_a_repeat_runs_again(
    client, github_client, monkeypatch
):
    # The run catches its own error and says "failed"; nothing is published.
    monkeypatch.setattr(webhooks, "process_pull_request_event", lambda *args, **kwargs: "failed")
    post_delivery(client, "pull_request", make_pull_request_payload())
    monkeypatch.undo()

    response = post_delivery(client, "pull_request", make_pull_request_payload())

    assert response.json() == {"status": "accepted", "delivery_id": DELIVERY_ID}
    assert len(github_client.published) == 1


def test_client_that_cannot_be_built_marks_the_delivery_failed(client):
    delivery_log = RecordingDeliveryLog()
    app.dependency_overrides[get_delivery_log] = lambda: delivery_log

    def fail_to_build(provider, model):
        raise ValueError("no API key for this provider")

    app.dependency_overrides[get_llm_client_factory] = lambda: fail_to_build

    post_delivery(client, "pull_request", make_pull_request_payload())

    assert delivery_log.finished == [("local", DELIVERY_ID, "failed")]


class UnwritableDeliveryLog(RecordingDeliveryLog):
    """A delivery log that claims, but cannot mark the end of a run."""

    def finish_delivery(
        self, tenant_id: str, *, delivery_id: str, status: FinishedDeliveryStatus
    ) -> None:
        raise StorageWriteError("cannot mark the delivery")


def test_delivery_that_cannot_be_marked_is_logged_and_the_run_is_kept(
    client, github_client, caplog
):
    app.dependency_overrides[get_delivery_log] = lambda: UnwritableDeliveryLog()

    response = post_delivery(client, "pull_request", make_pull_request_payload())

    assert response.status_code == 202
    assert len(github_client.published) == 1
    assert f"webhook {DELIVERY_ID}: could not mark the delivery done" in caplog.text


class UnreachableDeliveryLog(RecordingDeliveryLog):
    """A delivery log whose database is down."""

    def remember_delivery(
        self, tenant_id: str, *, delivery_id: str, event: str, action: str | None
    ) -> bool:
        raise OperationalError(
            "INSERT INTO webhook_deliveries", {}, Exception("connection refused")
        )


def test_database_that_is_down_gives_503_and_starts_no_check(client, github_client, llm_client):
    app.dependency_overrides[get_delivery_log] = lambda: UnreachableDeliveryLog()

    response = post_delivery(client, "pull_request", make_pull_request_payload())

    assert response.status_code == 503
    assert response.json() == {"detail": "storage is not available"}
    assert llm_client.call_count == 0
    assert github_client.published == []


class UnwritableDeliveryFile(RecordingDeliveryLog):
    """A file delivery log whose file cannot be written (a full disk, a file held on Windows)."""

    def remember_delivery(
        self, tenant_id: str, *, delivery_id: str, event: str, action: str | None
    ) -> bool:
        raise StorageWriteError(f"cannot claim the delivery {delivery_id}")


def test_delivery_file_that_cannot_be_written_gives_503_and_starts_no_check(
    client, github_client, llm_client
):
    app.dependency_overrides[get_delivery_log] = lambda: UnwritableDeliveryFile()

    response = post_delivery(client, "pull_request", make_pull_request_payload())

    assert response.status_code == 503
    assert response.json() == {"detail": "storage is not available"}
    assert llm_client.call_count == 0


def test_a_long_run_keeps_its_delivery_fresh_and_stops_when_it_ends(monkeypatch):
    # A run waiting for a lock outlives STALE_DELIVERY_AFTER; the heartbeat keeps its row fresh.
    monkeypatch.setattr(webhooks, "DELIVERY_HEARTBEAT", timedelta(milliseconds=10))
    delivery_log = RecordingDeliveryLog()

    with webhooks.keep_delivery_fresh(delivery_log, DELIVERY_ID):
        time.sleep(0.2)
    refreshed_count = len(delivery_log.refreshed)
    time.sleep(0.05)

    assert refreshed_count >= 2
    assert delivery_log.refreshed[0] == ("local", DELIVERY_ID)
    # The heartbeat thread ends with the run: no refresh comes after the with-block.
    assert len(delivery_log.refreshed) == refreshed_count


def test_the_background_run_refreshes_its_delivery_while_it_works(client, monkeypatch):
    # Without the heartbeat around the run, a run waiting for a lock would go stale.
    monkeypatch.setattr(webhooks, "DELIVERY_HEARTBEAT", timedelta(milliseconds=10))

    def slow_run(*arguments, **options):
        time.sleep(0.1)
        return "published"

    monkeypatch.setattr(webhooks, "process_pull_request_event", slow_run)
    delivery_log = RecordingDeliveryLog()
    app.dependency_overrides[get_delivery_log] = lambda: delivery_log

    post_delivery(client, "pull_request", make_pull_request_payload())

    assert delivery_log.refreshed
    assert delivery_log.finished == [("local", DELIVERY_ID, "done")]


class UnrefreshableDeliveryLog(RecordingDeliveryLog):
    """A delivery log that cannot refresh a delivery."""

    def refresh_delivery(self, tenant_id: str, *, delivery_id: str) -> None:
        raise StorageWriteError("cannot refresh the delivery")


def test_a_failed_refresh_is_logged_and_the_run_goes_on(monkeypatch, caplog):
    monkeypatch.setattr(webhooks, "DELIVERY_HEARTBEAT", timedelta(milliseconds=10))

    # The with-block ends normally: the refresh error stays in the heartbeat thread.
    with (
        caplog.at_level(logging.WARNING),
        webhooks.keep_delivery_fresh(UnrefreshableDeliveryLog(), DELIVERY_ID),
    ):
        time.sleep(0.05)

    assert f"webhook {DELIVERY_ID}: could not refresh the delivery" in caplog.text


def test_server_start_deletes_old_deliveries(monkeypatch):
    delivery_log = RecordingDeliveryLog()
    monkeypatch.setattr(api_app_module, "make_delivery_log", lambda storage, data_dir: delivery_log)

    # "with" runs the startup code (lifespan).
    with TestClient(app):
        pass

    assert delivery_log.clean_up_count == 1


def test_server_start_stops_on_the_paid_code_search_without_its_key(monkeypatch):
    monkeypatch.setattr(api_app_module, "make_delivery_log", lambda storage, data_dir: None)
    monkeypatch.setenv("PRDRIFT_CODE_SEARCH_MODE", "paid")
    monkeypatch.delenv("PRDRIFT_VOYAGE_API_KEY", raising=False)

    expected_error = "PRDRIFT_CODE_SEARCH_MODE=paid: PRDRIFT_VOYAGE_API_KEY"
    # "with" runs the startup code (lifespan), which raises before the server takes a request.
    with pytest.raises(ValueError, match=expected_error), TestClient(app):
        pass


MERGE_COMMIT_SHA = "c" * 40


def make_closed_payload(is_merged=True):
    payload = make_pull_request_payload(action="closed")
    payload["pull_request"]["merged"] = is_merged
    payload["pull_request"]["merge_commit_sha"] = MERGE_COMMIT_SHA
    if is_merged:
        payload["pull_request"]["merged_at"] = "2026-11-23T10:00:00Z"
    return payload


class RecordingMergeHistory(UnusedRunHistory):
    """Keeps the merges it is given; a PR's second merge answers False, as the table does."""

    def __init__(self, error: Exception | None = None) -> None:
        self.merges: list[tuple[str, PullRequestMerge]] = []
        self.error = error

    def save_run(self, tenant_id: str, run: RunRecord) -> None:
        raise AssertionError("a closed delivery must start no check")

    def save_merge(self, tenant_id: str, merge: PullRequestMerge) -> bool:
        if self.error is not None:
            raise self.error
        is_new = all(
            stored.pull_request_number != merge.pull_request_number for _, stored in self.merges
        )
        if is_new:
            self.merges.append((tenant_id, merge))
        return is_new


def use_run_history(run_history):
    settings = app.dependency_overrides[get_settings]()
    storage = dataclasses.replace(get_webhook_storage(settings), run_history=run_history)
    app.dependency_overrides[get_webhook_storage] = lambda: storage


def test_merged_pull_request_is_recorded_and_starts_no_check(client, github_client, llm_client):
    run_history = RecordingMergeHistory()
    use_run_history(run_history)

    response = post_delivery(client, "pull_request", make_closed_payload())

    assert response.status_code == 202
    assert response.json() == {"status": "merge recorded"}
    [(tenant_id, merge)] = run_history.merges
    assert tenant_id == "local"
    assert merge.repository.external_id == 1296269
    assert merge.pull_request_number == 7
    assert merge.merge_commit_sha == MERGE_COMMIT_SHA
    assert merge.merged_at.isoformat() == "2026-11-23T10:00:00+00:00"
    assert llm_client.call_count == 0
    assert github_client.change_requests == []
    assert github_client.published == []


def test_merge_sent_again_answers_duplicate(client):
    use_run_history(RecordingMergeHistory())
    post_delivery(client, "pull_request", make_closed_payload())

    response = post_delivery(
        client, "pull_request", make_closed_payload(), delivery_id=OTHER_DELIVERY_ID
    )

    assert response.json() == {"status": "duplicate"}


def test_pull_request_closed_without_a_merge_is_ignored(client):
    run_history = RecordingMergeHistory()
    use_run_history(run_history)

    response = post_delivery(client, "pull_request", make_closed_payload(is_merged=False))

    assert response.json()["reason"] == "pull request closed without a merge"
    assert run_history.merges == []


def test_merge_with_file_storage_is_ignored(client):
    use_run_history(None)

    response = post_delivery(client, "pull_request", make_closed_payload())

    assert response.json()["reason"] == "file storage keeps no merges"


def test_merged_pull_request_without_its_merge_time_is_400(client):
    use_run_history(RecordingMergeHistory())
    payload = make_closed_payload()
    del payload["pull_request"]["merged_at"]

    response = post_delivery(client, "pull_request", payload)

    assert response.status_code == 400


def test_merge_with_the_database_down_is_503_so_it_can_be_sent_again(client):
    use_run_history(RecordingMergeHistory(error=StorageWriteError("database is down")))

    response = post_delivery(client, "pull_request", make_closed_payload())

    assert response.status_code == 503
    assert response.json() == {"detail": "storage is not available"}


def test_a_cached_not_in_this_pr_from_before_the_rule_is_shown_as_missing(
    client, github_client, llm_client
):
    # ADR-0024: a cache entry written before the rule can hold the model's NOT_IN_THIS_PR under
    # the same key; it must not reach the comment as a status that only a person sets.
    post_delivery(client, "pull_request", make_pull_request_payload())
    settings = app.dependency_overrides[get_settings]()
    [cache_file] = (settings.data_dir / "check_cache").glob("*.json")
    cached = json.loads(cache_file.read_text(encoding="utf-8"))
    cached["statuses"][0]["status"] = "NOT_IN_THIS_PR"
    cache_file.write_text(json.dumps(cached), encoding="utf-8")

    post_delivery(
        client,
        "pull_request",
        make_pull_request_payload(action="reopened"),
        delivery_id=OTHER_DELIVERY_ID,
    )

    first_comment = github_client.published[0][2]
    second_comment = github_client.published[1][2]
    assert "only a person (PM or lead) sets" not in first_comment
    assert "only a person (PM or lead) sets" in second_comment
