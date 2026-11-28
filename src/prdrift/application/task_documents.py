"""A tracker task as a document: the "Done when" section of a Jira card (PRD F-05, F-06).

Our own cards are written to one template, so their "Done when" section holds the requirements;
"Process" and "Implementation notes" are not requirements and never reach the extraction. This is
a stopgap for those cards only: free-form task text and comments are read by the tracker phase
(F-05, F-19 - F-22, F-35). The adapter that reads a card lives in adapters/trackers/jira.py.
"""

import logging
import re
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict

from prdrift.config import JIRA_DOCUMENT_PREFIX
from prdrift.domain.models import Snapshot
from prdrift.domain.snapshot import build_markdown_anchors, compute_sha256
from prdrift.domain.task_text import convert_adf_to_markdown, find_done_when_sections

logger = logging.getLogger(__name__)

# A Jira issue key: the project key (a capital letter, then capitals, digits or "_") and a number.
JIRA_ISSUE_KEY_PATTERN = re.compile(r"[A-Z][A-Z0-9_]+-[1-9][0-9]*")


class TrackerTask(BaseModel):
    """One task read from a tracker: its key, title and description as ADF (JSON)."""

    model_config = ConfigDict(frozen=True)

    key: str
    summary: str
    # None when the card has no description at all.
    description: dict[str, Any] | None


class TrackerError(Exception):
    """The tracker could not give the task: one line for the user, never with the token in it."""


class TaskNotFoundError(TrackerError):
    """The tracker has no task with this key, or the account cannot see it.

    The only tracker error said in the PR: a wrong key is the PR's business. A login that fails,
    a timeout or a tracker that is down is not, so those stay in the server log.
    """


class MissingDoneWhenError(ValueError):
    """The task has no "Done when" section, or it is empty: nothing to check a PR against."""


# Reads one task by its key; raises TrackerError when the tracker cannot give it. A plain function
# type, not a port: Jira is the only tracker so far (AP-3).
TaskReader = Callable[[str], TrackerTask]


def check_jira_issue_key(key: str) -> str:
    """Return the key unchanged if it looks like "DRIFT-41"; raise ValueError otherwise."""
    # The key goes into the URL path of the Jira request, so nothing else may pass. fullmatch(),
    # not match() with "$": "$" also matches before a final "\n", so "DRIFT-41\n" would pass.
    if not JIRA_ISSUE_KEY_PATTERN.fullmatch(key):
        raise ValueError(f"a Jira key looks like DRIFT-41, got {key!r}")
    return key


def make_jira_document_name(key: str) -> str:
    """Return the name a Jira card is registered under, e.g. "jira:DRIFT-41"."""
    return f"{JIRA_DOCUMENT_PREFIX}{key}"


def cut_done_when_text(task: TrackerTask) -> str:
    """Return the Markdown of the task's "Done when" section; MissingDoneWhenError if none."""
    markdown = convert_adf_to_markdown(task.description)
    sections = find_done_when_sections(markdown)
    if not sections:
        raise MissingDoneWhenError(
            f"card {task.key} has no 'Done when' section: PRDrift reads the requirements of a "
            "card only from it"
        )
    if len(sections) > 1:
        # Both may hold requirements, but a template has one: the person fixes the card.
        logger.warning(
            "card %s has %d 'Done when' sections; only the first one is read",
            task.key,
            len(sections),
        )
    section = sections[0]
    # The first line is the heading itself.
    body_lines = section.splitlines()[1:]
    if not any(line.strip() for line in body_lines):
        raise MissingDoneWhenError(f"card {task.key} has an empty 'Done when' section")
    return section


def build_task_snapshot(task: TrackerTask) -> Snapshot:
    """Return the snapshot of a task: the text of its "Done when" section, nothing else."""
    markdown = cut_done_when_text(task)
    return Snapshot(
        source_kind="jira",
        source_name=task.key,
        # The source is this card's section, not a file. The key is in the hash, so a .md file or
        # another card with the same text is never taken for this card; the text alone gives
        # content_hash, so the same text is still extracted only once.
        source_hash=compute_sha256(f"{task.key}\n{markdown}".encode()),
        content_hash=compute_sha256(markdown.encode("utf-8")),
        markdown=markdown,
        anchors=build_markdown_anchors(markdown),
        # Comments of a card are not read here (F-19, the tracker phase).
        comments=(),
    )
