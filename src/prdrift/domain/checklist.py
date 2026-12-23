"""Build the living requirements checklist of one document version (PRD F-45, ADR-0010).

The checklist is a generated view, never a source of truth: it is built again from the approved
requirement set and the statuses of finished runs every time someone asks for it, and nobody edits
it by hand. Pure domain code: no I/O, the caller loads the requirements and the statuses.

The status shown is chosen in two steps (ADR-0016). First, only the newest run of each PR counts: a
later push of the same PR may have removed the code an earlier push was DONE for. Then the PRs are
compared: a DONE or CONTRADICTED wins over the other statuses, because only these two say what the
code does. A later PR that does not touch a requirement (MISSING, or NOT_IN_THIS_PR set by a person)
must not hide that another PR did it. Inside each of the two groups the newest run wins, and two runs
that finished at the same time are ordered by run id, so the same data always gives the same
checklist. Which runs count is decided by the caller when it loads the statuses: today every published run of every PR, open
ones too, so a PR sees its own check in the checklist at once. ADR-0016 counts only merged PRs for
the feature state, so each status says whether its PR is merged, and the checklist shows it.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from prdrift.domain.models import Requirement, RequirementStatus, Status

# Shown for a requirement that no run has judged yet, so a cell is never empty.
NOT_CHECKED: Literal["NOT CHECKED"] = "NOT CHECKED"
# The status of a checklist line: a status of a run, or NOT_CHECKED.
ChecklistStatus = Status | Literal["NOT CHECKED"]
# The order of statuses in the checklist header: problems first, then progress, then the rest.
# It must name every Status: test_checklist.py fails when a new status is added to the models.
STATUS_ORDER: tuple[ChecklistStatus, ...] = (
    "CONTRADICTED",
    "MISSING",
    "NEEDS_DECISION",
    "NOT_VERIFIED",
    "DONE",
    "NOT_IN_THIS_PR",
    NOT_CHECKED,
)
# The statuses that say what the code does: they change the feature state (ADR-0016).
DECISIVE_STATUSES: tuple[Status, ...] = ("DONE", "CONTRADICTED")
# Quotes stay short: a person scans the checklist, and an AI agent pays for every token it reads
# (ADR-0010, consequences).
MAX_QUOTE_CHARACTERS = 120
ELLIPSIS = "..."


@dataclass(frozen=True)
class JudgedStatus:
    """One status a finished run gave to one requirement, with the run it came from."""

    status: RequirementStatus
    # Which repository the PR is in: the host and its own id ("github/11"). Two repositories may
    # check the same document, and each has its own PR 7.
    repository: str
    pull_request_number: int
    # True when the PR is merged into its base branch now; False for an open or abandoned PR.
    is_merged: bool
    run_id: str
    finished_at: datetime


@dataclass(frozen=True)
class StatusSource:
    """Where the latest status of a requirement came from: which PR, which run, and when."""

    pull_request_number: int
    is_merged: bool
    run_id: str
    finished_at: datetime


@dataclass(frozen=True)
class ChecklistItem:
    """One line of the checklist: the approved requirement and its latest status."""

    req_id: str
    # The plain-language line of the requirement.
    text: str
    # A short verbatim quote from the document, cut to MAX_QUOTE_CHARACTERS.
    quote: str
    is_critical: bool
    is_ambiguous: bool
    # A Status, or NOT_CHECKED when no run has judged the requirement yet.
    status: ChecklistStatus
    # The diff lines the model quoted for the status, cut like the quote; None when there are none.
    evidence: str | None
    # None when no run has judged the requirement yet.
    source: StatusSource | None


@dataclass(frozen=True)
class Checklist:
    """The checklist of one document version; without an approved list it has no items."""

    document_name: str
    # None when the document has no approved requirement list.
    version_number: int | None
    items: tuple[ChecklistItem, ...]

    @property
    def has_approved_list(self) -> bool:
        """Return True when the checklist was built from an approved requirement list."""
        return self.version_number is not None

    def count_by_status(self) -> dict[ChecklistStatus, int]:
        """Return how many items have each status, in STATUS_ORDER, without zero counts."""
        counts: dict[ChecklistStatus, int] = {}
        for status in STATUS_ORDER:
            count = sum(1 for item in self.items if item.status == status)
            if count > 0:
                counts[status] = count
        return counts


def shorten_quote(text: str) -> str:
    """Return the text as it is, or cut to MAX_QUOTE_CHARACTERS with an ellipsis at the end."""
    if len(text) <= MAX_QUOTE_CHARACTERS:
        return text
    room_for_text = MAX_QUOTE_CHARACTERS - len(ELLIPSIS)
    return text[:room_for_text].rstrip() + ELLIPSIS


def choose_shown_statuses(
    judged_statuses: Iterable[JudgedStatus], req_ids: set[str]
) -> dict[str, JudgedStatus]:
    """Return the status to show per requirement id, only for the ids given.

    The newest run of each PR first, then the best of these over all PRs (rank_judged_status()).
    A status of a requirement that is not in the approved version is dropped: the requirement was
    removed or replaced, and its old status says nothing about the current list.
    """
    newest_by_pull_request: dict[tuple[str, str, int], JudgedStatus] = {}
    for judged_status in judged_statuses:
        req_id = judged_status.status.req_id
        if req_id not in req_ids:
            continue
        key = (req_id, judged_status.repository, judged_status.pull_request_number)
        newest = newest_by_pull_request.get(key)
        if newest is None or rank_run(judged_status) > rank_run(newest):
            newest_by_pull_request[key] = judged_status

    shown_statuses: dict[str, JudgedStatus] = {}
    for judged_status in newest_by_pull_request.values():
        req_id = judged_status.status.req_id
        shown = shown_statuses.get(req_id)
        if shown is None or rank_judged_status(judged_status) > rank_judged_status(shown):
            shown_statuses[req_id] = judged_status
    return shown_statuses


def rank_run(judged_status: JudgedStatus) -> tuple[datetime, str]:
    """Return the sort key of the run a status came from: the finish time, then the run id."""
    return (judged_status.finished_at, judged_status.run_id)


def rank_judged_status(judged_status: JudgedStatus) -> tuple[bool, tuple[datetime, str]]:
    """Return the sort key between PRs: DONE and CONTRADICTED first, then the newest run."""
    is_decisive = judged_status.status.status in DECISIVE_STATUSES
    return (is_decisive, rank_run(judged_status))


def read_requirement_number(req_id: str) -> int:
    """Return 12 for "REQ-012": REQ-1000 must come after REQ-999, not after REQ-100."""
    return int(req_id.removeprefix("REQ-"))


def build_checklist_item(
    requirement: Requirement, judged_status: JudgedStatus | None
) -> ChecklistItem:
    """Return the checklist line of one requirement with its shown status, or NOT_CHECKED."""
    status: ChecklistStatus
    if judged_status is None:
        status = NOT_CHECKED
        evidence = None
        source = None
    else:
        status = judged_status.status.status
        evidence = None
        if judged_status.status.diff_quote is not None:
            evidence = shorten_quote(judged_status.status.diff_quote)
        source = StatusSource(
            pull_request_number=judged_status.pull_request_number,
            is_merged=judged_status.is_merged,
            run_id=judged_status.run_id,
            finished_at=judged_status.finished_at,
        )
    return ChecklistItem(
        req_id=requirement.req_id,
        text=requirement.text,
        quote=shorten_quote(requirement.quote),
        is_critical=requirement.critical,
        is_ambiguous=requirement.ambiguous,
        status=status,
        evidence=evidence,
        source=source,
    )


def build_checklist(
    document_name: str,
    version_number: int | None,
    approved_requirements: Sequence[Requirement] | None,
    judged_statuses: Iterable[JudgedStatus],
) -> Checklist:
    """Return the checklist of one approved document version, sorted by requirement id.

    approved_requirements and version_number are both None when the document has no approved list:
    the checklist then has no items and no version. Only one of them None is a caller's mistake and
    raises ValueError. judged_statuses are the statuses of finished runs of the PRs that count.
    """
    if (approved_requirements is None) != (version_number is None):
        raise ValueError("approved_requirements and version_number must both be given or both None")
    if approved_requirements is None or version_number is None:
        return Checklist(document_name=document_name, version_number=None, items=())
    req_ids = {requirement.req_id for requirement in approved_requirements}
    shown_statuses = choose_shown_statuses(judged_statuses, req_ids)
    sorted_requirements = sorted(
        approved_requirements,
        key=lambda requirement: read_requirement_number(requirement.req_id),
    )
    items = tuple(
        build_checklist_item(requirement, shown_statuses.get(requirement.req_id))
        for requirement in sorted_requirements
    )
    return Checklist(document_name=document_name, version_number=version_number, items=items)
