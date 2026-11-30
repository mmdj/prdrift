"""Render the living requirements checklist as Markdown (PRD F-45, ADR-0010).

Requirement text and quotes come from the model and from the document, and evidence comes from the
PR diff, so all of it is untrusted (rule 4). It goes through the same escaping as the PR comment
(domain/pull_request_comment.py): one cell stays one cell, no HTML, no mentions, no links.

Pure text work, so it lives in domain/: "prdrift checklist" prints the whole page, and the PR
comment folds the same body into a <details> section (render_checklist_details()).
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
    heading = f"## Requirements checklist: {safe_name}, version {checklist.version_number}"
    return "\n".join([heading, "", *render_checklist_body(checklist)])


def render_checklist_body(checklist: Checklist) -> list[str]:
    """Return the counts line and the table, or the counts and a note for an empty list."""
    lines = [describe_counts(checklist)]
    if not checklist.items:
        lines.extend(["", EMPTY_LIST_NOTE])
        return lines
    lines.append("")
    lines.extend(TABLE_HEADER)
    lines.extend(render_checklist_row(item) for item in checklist.items)
    return lines


def describe_checklist_title(checklist: Checklist) -> str:
    """Return "Requirements checklist (pricing v3)", with the document name made safe."""
    safe_name = make_list_item(checklist.document_name)
    return f"Requirements checklist ({safe_name} v{checklist.version_number})"


def render_checklist_details(checklist: Checklist) -> str:
    """Return the checklist folded into a <details> section for the PR comment (F-45).

    No "##" heading inside: the comment's own title is "###", and the summary line names the
    document and the version instead.
    """
    return "\n".join(
        [
            f"<details><summary>{describe_checklist_title(checklist)}</summary>",
            "",
            *render_checklist_body(checklist),
            "",
            "</details>",
        ]
    )


def render_checklist_cut_note(checklist: Checklist, command_name: str | None) -> str:
    """Return the line that replaces the section when the PR comment is too long.

    command_name is the name "prdrift checklist" takes; None for a prd: file of a repository,
    which the command cannot open (it finds documents registered by name only).
    """
    note = f"{describe_checklist_title(checklist)} left out: the comment is too long."
    if command_name is None:
        return note
    # Inside a code span only a backtick or a line break could end it early. Names have neither
    # in practice; dropping them keeps the span closed whatever the name is.
    command = " ".join(f"prdrift checklist {command_name}".replace("`", "").split())
    return f"{note} Full checklist: `{command}`"
