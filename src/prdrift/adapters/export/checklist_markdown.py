"""Render the living requirements checklist as Markdown (PRD F-45, ADR-0010).

Requirement text and quotes come from the model and from the document, and evidence comes from the
PR diff, so all of it is untrusted (rule 4). It goes through the same escaping as the PR comment
(domain/pull_request_comment.py): one cell stays one cell, no HTML, no mentions, no links.
"""

from datetime import UTC

from prdrift.domain.checklist import Checklist, ChecklistItem, StatusSource
from prdrift.domain.pull_request_comment import (
    count_requirements,
    make_list_item,
    make_table_cell,
)

TABLE_HEADER = (
    "| REQ-ID | Requirement | Quote | Flags | Status | Evidence | Source |",
    "|---|---|---|---|---|---|---|",
)
EMPTY_LIST_NOTE = "The approved list has no requirements."


def describe_item_flags(item: ChecklistItem) -> str:
    """Return "critical, ambiguous", one of them, or an empty text."""
    flags = []
    if item.is_critical:
        flags.append("critical")
    if item.is_ambiguous:
        flags.append("ambiguous")
    return ", ".join(flags)


def describe_source(source: StatusSource | None) -> str:
    """Return "PR #12, 2026-11-29 14:05 UTC", or an empty text when no run judged the item.

    A PR that is not merged says so: its status may never reach the product (ADR-0016).
    """
    if source is None:
        return ""
    finished_at = source.finished_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M")
    pull_request = f"PR #{source.pull_request_number}"
    if not source.is_merged:
        pull_request += " (not merged)"
    return f"{pull_request}, {finished_at} UTC"


def render_checklist_row(item: ChecklistItem) -> str:
    """Return one table row; free text is escaped, ids and statuses were validated before."""
    evidence = ""
    if item.evidence is not None:
        evidence = make_table_cell(item.evidence)
    return (
        f"| {item.req_id} | {make_table_cell(item.text)} | {make_table_cell(item.quote)} "
        f"| {describe_item_flags(item)} | {item.status} | {evidence} "
        f"| {describe_source(item.source)} |"
    )


def describe_counts(checklist: Checklist) -> str:
    """Return "5 requirements: 1 MISSING, 2 DONE, 2 NOT CHECKED." for the header."""
    total = count_requirements(len(checklist.items))
    counts = checklist.count_by_status()
    if not counts:
        return f"{total}."
    parts = [f"{count} {status}" for status, count in counts.items()]
    return f"{total}: {', '.join(parts)}."


def render_checklist_markdown(checklist: Checklist) -> str:
    """Return the checklist as Markdown: a header with counts, then one table sorted by REQ-ID."""
    # The document name is typed by a person or comes from .prdrift.yml: made safe too.
    safe_name = make_list_item(checklist.document_name)
    if not checklist.has_approved_list:
        return f"No approved requirements for {safe_name}."
    lines = [
        f"## Requirements checklist: {safe_name}, version {checklist.version_number}",
        "",
        describe_counts(checklist),
    ]
    if not checklist.items:
        lines.extend(["", EMPTY_LIST_NOTE])
        return "\n".join(lines)
    lines.append("")
    lines.extend(TABLE_HEADER)
    lines.extend(render_checklist_row(item) for item in checklist.items)
    return "\n".join(lines)
