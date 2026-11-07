"""POST /v1/webhooks/github: signed GitHub deliveries (PRD F-12, NFR-1)."""

import json
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from prdrift.application.ingest_webhook import (
    IssueCommentEvent,
    PullRequestEvent,
    verify_github_signature,
)
from prdrift.entrypoints.api.dependencies import ApiSettings, get_settings

logger = logging.getLogger(__name__)

# GitHub caps a webhook payload at 25 MB, but a usual pull_request or issue_comment delivery is
# tens of KB (an estimate, not measured yet). The largest real case: an issue_comment carries the
# comment and the PR description, up to 65 536 characters each. If GitHub writes an emoji as
# "\ud83d\ude00" (12 bytes), that is about 1.6 MB, so the limit is 2 MB. It is not 25 MB because
# the body sits in memory before the signature check: 100 unsigned requests then take 200 MB.
MAX_WEBHOOK_BODY_BYTES = 2_000_000
# One message for a missing and a wrong signature: the detail must not help to guess which.
INVALID_SIGNATURE_DETAIL = "invalid signature"
# pull_request actions that can change what the PR does (PRD F-12); "labeled", "assigned",
# "closed" and the rest cannot.
CHECKED_PULL_REQUEST_ACTIONS = {"opened", "synchronize", "reopened", "ready_for_review"}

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
    return JSONResponse(status_code=202, content={"status": "ignored", "reason": reason})


# "async def": the body is read with await, and nothing here waits on a blocking call.
@router.post(
    "/v1/webhooks/github",
    status_code=202,
    responses={
        202: {"description": "Accepted, ignored with a reason, or pong for a ping"},
        400: {"description": "Signed body that is not a JSON object or lacks the fields we use"},
        401: {"description": "Missing or wrong X-Hub-Signature-256"},
        413: {"description": "Body over 2 MB"},
        503: {"description": "PRDRIFT_GITHUB_WEBHOOK_SECRET is not set on this server"},
    },
)
async def receive_github_webhook(
    request: Request,
    settings: Annotated[ApiSettings, Depends(get_settings)],
) -> JSONResponse:
    """Check the signature of a GitHub delivery, then accept or ignore it (PRD F-12, NFR-1)."""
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

    try:
        if event == "pull_request":
            pull_request_event = PullRequestEvent.model_validate(payload)
            if pull_request_event.action not in CHECKED_PULL_REQUEST_ACTIONS:
                return make_ignored_response(
                    f"pull_request action {pull_request_event.action!r} is not checked"
                )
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
        else:
            return make_ignored_response(f"event {event!r} is not handled")
    except ValidationError as error:
        # Signed by GitHub but not the shape we expect (a GitHub API change?): the field errors
        # go to the log; GitHub shows the answer only in the webhook's delivery list.
        logger.warning("webhook %s: %s payload does not match: %s", delivery_id, event, error)
        return JSONResponse(
            status_code=400, content={"detail": f"{event} payload does not match {error.title}"}
        )

    # Day 4 starts the check here, in the background; for now the delivery is only accepted.
    logger.info("webhook %s: accepted %s", delivery_id, event)
    return JSONResponse(status_code=202, content={"status": "accepted", "delivery_id": delivery_id})
