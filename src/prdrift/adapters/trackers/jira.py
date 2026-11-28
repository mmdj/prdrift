"""Jira Cloud adapter: read one card's title and description through the REST API (PRD F-05).

Read only: PRDrift never writes to Jira. Basic auth with the account's email and an API token
(PRDRIFT_JIRA_EMAIL, PRDRIFT_JIRA_API_TOKEN). The token lives only in the HTTP client's auth: it is
never stored on the object, logged or put in an error message.
"""

import logging
from typing import Any, Self

import httpx

from prdrift.application.task_documents import (
    TaskNotFoundError,
    TrackerError,
    TrackerTask,
    check_jira_issue_key,
)
from prdrift.config import JiraSettings

logger = logging.getLogger(__name__)

# Only the two fields the document needs: the whole card is much larger.
ISSUE_FIELDS = "summary,description"
# Jira answers in well under a second; like the GitHub client, connecting has a shorter limit.
DEFAULT_TIMEOUT_SECONDS = 20.0
CONNECT_TIMEOUT_SECONDS = 10.0


def read_task_fields(issue: Any, key: str) -> TrackerTask:
    """Return the task from Jira's issue JSON; TrackerError if the answer is not one."""
    fields = issue.get("fields") if isinstance(issue, dict) else None
    if not isinstance(fields, dict):
        raise TrackerError(f"Jira sent no fields for card {key}")
    summary = fields.get("summary")
    if not isinstance(summary, str):
        summary = ""
    description = fields.get("description")
    # API v3 sends the description as an ADF document, or null for an empty one.
    if not isinstance(description, dict):
        description = None
    return TrackerTask(key=key, summary=summary, description=description)


def raise_for_error_status(response: httpx.Response, key: str) -> None:
    """Raise a TrackerError with one line for a 4xx or 5xx answer; do nothing for a success."""
    if not response.is_error:
        return
    status_code = response.status_code
    if status_code == 401:
        raise TrackerError(
            "Jira rejected the login (401): check PRDRIFT_JIRA_EMAIL and PRDRIFT_JIRA_API_TOKEN; "
            "the token may be wrong or expired"
        )
    if status_code == 403:
        raise TrackerError(f"Jira refused access to card {key} (403): check the account's access")
    if status_code == 404:
        # Jira answers 404, not 403, for a card the account cannot see.
        raise TaskNotFoundError(f"card {key} not found in Jira (404), or the account cannot see it")
    if status_code == 429 or status_code >= 500:
        raise TrackerError(f"Jira failed on card {key} (HTTP {status_code}); try again later")
    raise TrackerError(f"Jira answered HTTP {status_code} for card {key}")


class JiraClient:
    """Read cards from one Jira Cloud site."""

    def __init__(
        self,
        base_url: str,
        email: str,
        api_token: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Prepare a client; no request is sent yet. Tests pass an httpx.MockTransport."""
        if not base_url or not email or not api_token:
            raise ValueError(
                "Jira needs PRDRIFT_JIRA_BASE_URL, PRDRIFT_JIRA_EMAIL and PRDRIFT_JIRA_API_TOKEN"
            )
        self.timeout_seconds = timeout_seconds
        timeout = httpx.Timeout(
            timeout_seconds, connect=min(CONNECT_TIMEOUT_SECONDS, timeout_seconds)
        )
        self.http_client = httpx.Client(
            base_url=base_url,
            auth=httpx.BasicAuth(email, api_token),
            headers={"Accept": "application/json", "User-Agent": "prdrift"},
            timeout=timeout,
            transport=transport,
        )

    def close(self) -> None:
        """Close the connections of the HTTP client."""
        self.http_client.close()

    def __enter__(self) -> Self:
        """Let the client be used in a with-block, which closes it at the end."""
        return self

    def __exit__(self, *exception_info: object) -> None:
        """Close the client when the with-block ends, also after an error."""
        self.close()

    def read_task(self, key: str) -> TrackerTask:
        """Return the title and description of one card; TrackerError if Jira cannot give it."""
        check_jira_issue_key(key)
        path = f"/rest/api/3/issue/{key}"
        # The path only: the auth header holds the token.
        logger.debug("Jira GET %s", path)
        try:
            response = self.http_client.get(path, params={"fields": ISSUE_FIELDS})
        except httpx.TimeoutException:
            raise TrackerError(
                f"Jira did not answer in {self.timeout_seconds:g} s for card {key}; try again later"
            ) from None
        except httpx.HTTPError as error:
            # The error type only: httpx messages are short, but nothing of the request is needed.
            raise TrackerError(
                f"cannot reach Jira at {self.http_client.base_url} ({type(error).__name__}): "
                "check PRDRIFT_JIRA_BASE_URL and the network"
            ) from None
        raise_for_error_status(response, key)
        try:
            issue = response.json()
        except ValueError:
            # A proxy or a login page can answer with HTML instead of JSON.
            raise TrackerError(f"Jira sent no JSON for card {key}") from None
        return read_task_fields(issue, key)


def read_jira_task(settings: JiraSettings, key: str) -> TrackerTask:
    """Read one card with a client of its own, closed right after; TrackerError on failure."""
    # A client per card, not one for the server's life: a PR run reads one card, and a run in a
    # worker thread must not share connections with another run.
    with JiraClient(
        settings.base_url, settings.email, settings.api_token.get_secret_value()
    ) as jira_client:
        return jira_client.read_task(key)
