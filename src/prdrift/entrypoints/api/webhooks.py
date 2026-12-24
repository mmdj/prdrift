"""POST /v1/webhooks/github: signed GitHub deliveries (PRD F-12, NFR-1).

A pull_request delivery of a merged PR is only recorded, for the feature state (ADR-0016).
"""

import json
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from prdrift.adapters.storage.delivery_status import DELIVERY_HEARTBEAT, FinishedDeliveryStatus
from prdrift.adapters.storage.factory import DeliveryLog
from prdrift.application.accounting import LOCAL_TENANT_ID, new_run_id
from prdrift.application.ingest_webhook import (
    WebhookStorage,
    process_pull_request_event,
    read_pull_request_merge,
    verify_github_signature,
)
from prdrift.application.storage_errors import StorageWriteError
from prdrift.application.task_documents import TaskReader
from prdrift.application.triggers import (
    COMMAND_AUTHOR_ASSOCIATIONS,
    PULL_REQUEST_ACTIONS,
    log_skipped,
    read_comment_trigger,
)
from prdrift.application.webhook_events import IssueCommentEvent, PullRequestEvent
from prdrift.entrypoints.api.dependencies import (
    ApiSettings,
    GitHubClientFactory,
    LLMClientFactory,
    get_delivery_log,
    get_github_client_factory,
    get_llm_client_factory,
    get_settings,
    get_tracker_task_reader,
    get_webhook_storage,
)

logger = logging.getLogger(__name__)

# GitHub caps a webhook payload at 25 MB, but a usual pull_request or issue_comment delivery is
# tens of KB (an estimate, not measured yet). The largest real case: an issue_comment carries the
# comment and the PR description, up to 65 536 characters each. If GitHub writes an emoji as
# "\ud83d\ude00" (12 bytes), that is about 1.6 MB, so the limit is 2 MB. It is not 25 MB because
# the body sits in memory before the signature check: 100 unsigned requests then take 200 MB.
MAX_WEBHOOK_BODY_BYTES = 2_000_000
# One message for a missing and a wrong signature: the detail must not help to guess which.
INVALID_SIGNATURE_DETAIL = "invalid signature"
# GitHub sends a GUID of 36 characters. The header is outside the signed body, and its value is
# stored, so a long one is refused.
MAX_DELIVERY_ID_CHARACTERS = 100

router = APIRouter(tags=["webhooks"])


async def read_body_within_limit(request: Request, limit_bytes: int) -> bytes | None:
    """Return the request body, or None as soon as it grows over the limit."""
    # Read in chunks instead of request.body(): request.body() would load a body of any size into
    # memory first, and only then could we check the size.
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit_bytes:
            return None
    return bytes(body)


def make_ignored_response(reason: str) -> JSONResponse:
    """Return 202 for a delivery we do not act on: GitHub treats any other code as a failure."""
    # Logged, because GitHub and smee show only "202" and a dropped command is otherwise silent.
    logger.info("webhook: ignored: %s", reason)
    return JSONResponse(status_code=202, content={"status": "ignored", "reason": reason})


def record_merge(event: PullRequestEvent, storage: WebhookStorage) -> JSONResponse:
    """Store a merged PR for the feature state (ADR-0016); a closed delivery starts no check."""
    try:
        merge = read_pull_request_merge(event)
    except ValueError as error:
        logger.warning("webhook: %s", error)
        return JSONResponse(status_code=400, content={"detail": str(error)})
    if merge is None:
        return make_ignored_response("pull request closed without a merge")
    if storage.run_history is None:
        return make_ignored_response("file storage keeps no merges")
    # Called directly, like the delivery log below: one short INSERT. No delivery record is needed:
    # the table keeps one row per PR, so a delivery sent again adds nothing (AP-7).
    try:
        is_new_merge = storage.run_history.save_merge(LOCAL_TENANT_ID, merge)
    except StorageWriteError:
        # Not recorded, so GitHub's "Redeliver" can send it again once the database is back.
        logger.warning("webhook: the merge could not be stored", exc_info=True)
        return JSONResponse(status_code=503, content={"detail": "storage is not available"})
    repository = merge.repository.full_name
    if not is_new_merge:
        logger.info("webhook: merge of %s#%d stored before", repository, merge.pull_request_number)
        return JSONResponse(status_code=202, content={"status": "duplicate"})
    logger.info("webhook: merge of %s#%d stored", repository, merge.pull_request_number)
    return JSONResponse(status_code=202, content={"status": "merge recorded"})


@contextmanager
def keep_delivery_fresh(delivery_log: DeliveryLog, delivery_id: str) -> Iterator[None]:
    """Refresh the delivery's time every DELIVERY_HEARTBEAT while the with-block runs.

    A run can wait half an hour for a lock, longer than STALE_DELIVERY_AFTER: without the refresh
    a redelivery would take a live run for a dead one and start a second run of the same event.
    """
    is_finished = threading.Event()

    def refresh_until_finished() -> None:
        # wait() returns True as soon as the run ends, so the loop stops at once.
        while not is_finished.wait(DELIVERY_HEARTBEAT.total_seconds()):
            try:
                delivery_log.refresh_delivery(LOCAL_TENANT_ID, delivery_id=delivery_id)
            except StorageWriteError:
                # The run goes on; at worst its row goes stale and a redelivery runs it twice.
                logger.warning(
                    "webhook %s: could not refresh the delivery", delivery_id, exc_info=True
                )

    # A daemon thread: a server that stops does not wait for it.
    heartbeat = threading.Thread(
        target=refresh_until_finished, name=f"delivery-{delivery_id}", daemon=True
    )
    heartbeat.start()
    try:
        yield
    finally:
        is_finished.set()
        heartbeat.join()


def run_check_in_background(
    event: PullRequestEvent | IssueCommentEvent,
    delivery_id: str,
    github_token: str,
    llm_provider: str,
    storage: WebhookStorage,
    delivery_log: DeliveryLog,
    make_github_client: GitHubClientFactory,
    make_llm_client: LLMClientFactory,
    read_tracker_task: TaskReader | None = None,
) -> None:
    """Build the clients, run the check and mark the delivery; called after the 202 was sent."""
    # A plain "def": Starlette runs it in a worker thread, so the slow GitHub and LLM calls do not
    # stop the server from answering other deliveries (NFR-1).
    run_id = new_run_id()
    logger.info("webhook %s: run %s started", delivery_id, run_id)
    delivery_status: FinishedDeliveryStatus
    try:
        llm_client = make_llm_client(llm_provider, None)
        with (
            keep_delivery_fresh(delivery_log, delivery_id),
            make_github_client(github_token) as github_client,
        ):
            outcome = process_pull_request_event(
                event,
                github_client,
                github_client,
                github_client.get_file_text,
                llm_client,
                storage,
                run_id=run_id,
                delivery_id=delivery_id,
                read_tracker_task=read_tracker_task,
            )
        if outcome == "failed":
            delivery_status = "failed"
        else:
            delivery_status = "done"
    # process_pull_request_event() logs its own errors; this catches a client that cannot be built.
    except Exception:
        logger.exception("webhook %s: run %s could not start", delivery_id, run_id)
        delivery_status = "failed"
    # Only now is a repeat of this delivery a duplicate. If the server dies before this line, the
    # row stays "received" and is no longer refreshed, so a redelivery after STALE_DELIVERY_AFTER
    # runs the check again.
    try:
        delivery_log.finish_delivery(
            LOCAL_TENANT_ID, delivery_id=delivery_id, status=delivery_status
        )
    except StorageWriteError:
        # The run itself is over; the row stays "received" and becomes claimable once stale.
        logger.warning(
            "webhook %s: could not mark the delivery %s",
            delivery_id,
            delivery_status,
            exc_info=True,
        )
    else:
        logger.info("webhook %s: run %s marked %s", delivery_id, run_id, delivery_status)


# "async def": the body is read with await.
@router.post(
    "/v1/webhooks/github",
    status_code=202,
    responses={
        202: {
            "description": "Accepted, duplicate, ignored with a reason, merge recorded, "
            "or pong for a ping"
        },
        400: {
            "description": "Signed body that is not a JSON object or lacks the fields we use, "
            "a merged PR without its merge commit, or a missing or too long X-GitHub-Delivery"
        },
        401: {"description": "Missing or wrong X-Hub-Signature-256"},
        413: {"description": "Body over 2 MB"},
        503: {
            "description": "The webhook secret or the GitHub token is not set on this server, "
            "or its database is not available"
        },
    },
)
async def receive_github_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    settings: Annotated[ApiSettings, Depends(get_settings)],
    storage: Annotated[WebhookStorage, Depends(get_webhook_storage)],
    delivery_log: Annotated[DeliveryLog, Depends(get_delivery_log)],
    make_github_client: Annotated[GitHubClientFactory, Depends(get_github_client_factory)],
    make_llm_client: Annotated[LLMClientFactory, Depends(get_llm_client_factory)],
    read_tracker_task: Annotated[TaskReader | None, Depends(get_tracker_task_reader)],
) -> JSONResponse:
    """Check a GitHub delivery, drop repeats, and start the check in the background (F-12, NFR-1)."""
    secret = settings.github_webhook_secret
    if secret is None:
        # Without a secret no delivery can be trusted: "not available here", like a missing key.
        logger.warning("webhook: PRDRIFT_GITHUB_WEBHOOK_SECRET is not set")
        return JSONResponse(status_code=503, content={"detail": "webhook is not configured"})

    body = await read_body_within_limit(request, MAX_WEBHOOK_BODY_BYTES)
    if body is None:
        # Logged: if a real PR ever hits the limit, its check is lost, and only the log shows why.
        logger.warning(
            "webhook %s: rejected a body over %d bytes",
            request.headers.get("X-GitHub-Delivery"),
            MAX_WEBHOOK_BODY_BYTES,
        )
        return JSONResponse(status_code=413, content={"detail": "body is too large"})

    # The signature first: nothing reads an unsigned body, not even the JSON parser.
    signature_header = request.headers.get("X-Hub-Signature-256")
    if not verify_github_signature(secret, body, signature_header):
        logger.warning("webhook: rejected a delivery with a missing or wrong signature")
        return JSONResponse(status_code=401, content={"detail": INVALID_SIGNATURE_DETAIL})

    try:
        payload = json.loads(body)
    except ValueError:
        # Covers JSONDecodeError and UnicodeDecodeError (a body that is not UTF-8).
        payload = None
    if not isinstance(payload, dict):
        return JSONResponse(status_code=400, content={"detail": "body is not a JSON object"})

    event = request.headers.get("X-GitHub-Event")
    delivery_id = request.headers.get("X-GitHub-Delivery")
    if event == "ping":
        # GitHub sends ping once, when the webhook is created.
        return JSONResponse(status_code=202, content={"status": "pong"})

    checked_event: PullRequestEvent | IssueCommentEvent
    try:
        if event == "pull_request":
            pull_request_event = PullRequestEvent.model_validate(payload)
            # A merged PR changes no code under review: it is only recorded.
            if pull_request_event.action == "closed":
                return record_merge(pull_request_event, storage)
            if pull_request_event.action not in PULL_REQUEST_ACTIONS:
                return make_ignored_response(
                    f"pull_request action {pull_request_event.action!r} is not checked"
                )
            checked_event = pull_request_event
        elif event == "issue_comment":
            comment_event = IssueCommentEvent.model_validate(payload)
            # Only a new comment can be a command: deleting or editing "/drift check" must not
            # start another paid check.
            if comment_event.action != "created":
                return make_ignored_response(
                    f"issue_comment action {comment_event.action!r} is not checked"
                )
            if not comment_event.issue.is_pull_request:
                return make_ignored_response("comment is not on a pull request")
            # Here and not only in the background: most PR comments, also our own, are not
            # commands, and they should not take a place in the delivery record. "/drift approve"
            # and "/drift reject" pass too: they decide on requirements and then check.
            if read_comment_trigger(comment_event.comment.body) is None:
                return make_ignored_response("comment is not a PRDrift command")
            # The background run checks the author too; here a stranger's command stops before it
            # takes a place in the delivery record and a worker thread.
            association = comment_event.comment.author_association
            if association not in COMMAND_AUTHOR_ASSOCIATIONS:
                reason = f"comment author association {association!r} may not run a command"
                # Names the pull request: a colleague may ask why their command did nothing.
                log_skipped(comment_event.repository.full_name, comment_event.issue.number, reason)
                return make_ignored_response(reason)
            checked_event = comment_event
        else:
            return make_ignored_response(f"event {event!r} is not handled")
    except ValidationError as error:
        # Signed by GitHub but not the shape we expect (a GitHub API change?): the field errors
        # go to the log; GitHub shows the answer only in the webhook's delivery list.
        logger.warning("webhook %s: %s payload does not match: %s", delivery_id, event, error)
        return JSONResponse(
            status_code=400, content={"detail": f"{event} payload does not match {error.title}"}
        )

    github_token = settings.github_token
    if github_token is None:
        # Checked before the delivery is recorded: once the token is set, it can be sent again.
        logger.warning("webhook %s: PRDRIFT_GITHUB_TOKEN is not set", delivery_id)
        return JSONResponse(status_code=503, content={"detail": "webhook is not configured"})
    if not delivery_id or len(delivery_id) > MAX_DELIVERY_ID_CHARACTERS:
        return JSONResponse(status_code=400, content={"detail": "bad X-GitHub-Delivery header"})

    # The claim: a new delivery, a failed one or one whose run died with its server (a "received"
    # row not refreshed for STALE_DELIVERY_AFTER) may run; the background run keeps its row fresh
    # and marks it done or failed at the end.
    # Called directly, without a worker thread and with no await around it: the server handles one
    # such step at a time, and the file version also holds a lock against the worker threads that
    # mark their deliveries. The table's INSERT ... ON CONFLICT DO UPDATE ... WHERE is atomic even
    # across server processes. Either step takes milliseconds while the storage works, so the
    # short wait does not matter (NFR-1); a stopped database holds the server up to its connect
    # timeout (5 s).
    # The tenant is the local one until deliveries name their tenant (M7, GitHub App).
    try:
        is_new_delivery = delivery_log.remember_delivery(
            LOCAL_TENANT_ID, delivery_id=delivery_id, event=event, action=checked_event.action
        )
    # SQLAlchemyError: the table's database is down. StorageWriteError: the delivery file cannot
    # be read or written (a full disk, a file held by another program on Windows).
    except SQLAlchemyError, StorageWriteError:
        # The server's setup, not the sender's mistake: 503 says "not available here", as for a
        # missing secret. The delivery is not recorded, so it can be sent again later.
        logger.warning("webhook %s: the storage is not available", delivery_id, exc_info=True)
        return JSONResponse(status_code=503, content={"detail": "storage is not available"})
    if not is_new_delivery:
        logger.info("webhook %s: duplicate %s", delivery_id, event)
        return JSONResponse(
            status_code=202, content={"status": "duplicate", "delivery_id": delivery_id}
        )

    background_tasks.add_task(
        run_check_in_background,
        checked_event,
        delivery_id,
        github_token,
        settings.llm_provider,
        storage,
        delivery_log,
        make_github_client,
        make_llm_client,
        read_tracker_task,
    )
    logger.info("webhook %s: accepted %s", delivery_id, event)
    return JSONResponse(status_code=202, content={"status": "accepted", "delivery_id": delivery_id})
