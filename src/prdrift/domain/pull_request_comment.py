"""Render the one PR comment of a check (PRD F-14). Pure text work: no I/O.

Reasons, evidence and undocumented behaviour come from the model, and the model read the PR, so this
text is untrusted (rule 4). Before it goes into the comment it is made harmless:
- "@" gets a zero-width space after it, so "@user" or "@org/team" never notifies anyone;
- "<" and ">" become "&lt;" and "&gt;", so the text cannot open an HTML comment ("<!--") that would
  hide the rest of our comment, or add any other HTML;
- Markdown marks ("[", "]", "!", "`", "*", "_", "~") get a backslash, so the text cannot add a link,
  an image or bold text in the name of PRDrift; it still looks the same. A bare "https://..." is
  still turned into a link by GitHub;
- our comment marker is removed, so the text cannot pose as the marker;
- inside a table cell "|" is escaped and a new line becomes "<br>", so one cell stays one cell;
- a list item is one line and cannot start a heading or a nested list.
"""

import re
from collections.abc import Sequence

from prdrift.domain.cost import is_free_call
from prdrift.domain.models import DocumentCheckResult, RequirementStatus

# Hidden in the rendered comment; the publisher finds our comment by it on the next run.
PULL_REQUEST_COMMENT_MARKER = "<!-- prdrift -->"
# The diff alone cannot tell "forgotten" from "planned for a later PR", so the text says both and
# blames nobody (PRD OQ-9).
MISSING_SECTION_NOTE = (
    "The changed code does not implement these requirements yet. They may be forgotten or planned "
    "for a later PR. This is not an error and does not block the merge."
)
# The short form of a commit id that GitHub itself shows and turns into a link.
SHORT_COMMIT_SHA_CHARACTERS = 7
# GitHub refuses a comment longer than 65 536 characters; the rest is room for safety.
MAX_COMMENT_CHARACTERS = 60_000
# Placed right after "@": the mention no longer matches a user name, and the reader sees no change.
ZERO_WIDTH_SPACE = "\u200b"
# Marks that turn plain text into a link, an image, code, bold, italics or strikethrough.
MARKDOWN_MARKS = ("[", "]", "!", "`", "*", "_", "~")
# A line that starts with one of these, or with "1." / "1)", would start a heading or a list.
BLOCK_START_MARKS = ("#", "+", "-")
NUMBERED_LIST_START = re.compile(r"^(\d+)([.)])")


def remove_comment_marker(text: str) -> str:
    """Remove every copy of the comment marker, also one that a first removal puts together."""
    # One pass is not enough: removing the inner marker from "<!-- pr<!-- prdrift -->drift -->"
    # leaves a new marker behind.
    while PULL_REQUEST_COMMENT_MARKER in text:
        text = text.replace(PULL_REQUEST_COMMENT_MARKER, "")
    return text


def make_safe_text(text: str) -> str:
    """Return model text that cannot notify people, add HTML or pose as the comment marker."""
    text = remove_comment_marker(text)
    # Backslashes first, before we add our own: a model's "\[" or "\|" would otherwise become "\\["
    # or "\\|", where Markdown reads "\\" as one backslash and the mark works again. "\\" still
    # shows as one "\", so nothing looks different.
    text = text.replace("\\", "\\\\")
    text = text.replace("<", "&lt;").replace(">", "&gt;")
    for mark in MARKDOWN_MARKS:
        text = text.replace(mark, "\\" + mark)
    return text.replace("@", "@" + ZERO_WIDTH_SPACE)


def make_table_cell(text: str) -> str:
    """Return model text that stays inside one Markdown table cell."""
    text = make_safe_text(text).replace("|", "\\|")
    # "\r\n" first: otherwise it would give "\r<br>" with a stray carriage return.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text.strip().replace("\n", "<br>")


def make_list_item(text: str) -> str:
    """Return model text as one line that cannot start a heading or a nested list."""
    line = " ".join(make_safe_text(text).split())
    if line.startswith(BLOCK_START_MARKS):
        return "\\" + line
    # "1. text" after "- " would start a numbered list inside the item; "1\. text" stays text.
    return NUMBERED_LIST_START.sub(r"\1\\\2", line)


def format_cost(cost_usd: float | None, provider: str, model: str) -> str:
    """Return the run's cost for the footer: the dollar amount, "n/a (free provider)" or unknown."""
    if cost_usd is not None:
        return f"cost ${cost_usd:.4f}"
    # None comes from a free call or from a paid call without token counts. One run uses one
    # provider and model, so they tell the two apart: an Ollama cloud model is paid, a local one
    # is not. The words match the CLI.
    if is_free_call(provider, model):
        return "cost n/a (free provider)"
    return "cost unknown"


def cut_to_comment_limit(main_part: str, footer: str, run_id: str) -> str:
    """Join main part and footer; if too long, cut the main part, never the footer (PRD F-14)."""
    body = f"{main_part}\n\n{footer}"
    if len(body) <= MAX_COMMENT_CHARACTERS:
        return body
    note = f"\n\n_Comment cut to {MAX_COMMENT_CHARACTERS} characters; run `{run_id}` has the rest._"
    room_for_main_part = MAX_COMMENT_CHARACTERS - len(note) - len(footer) - len("\n\n")
    return f"{main_part[:room_for_main_part]}{note}\n\n{footer}"


def render_status_table(statuses: list[RequirementStatus]) -> list[str]:
    """Return the lines of the status table, one row per status."""
    lines = ["| REQ-ID | Status | Reason | Evidence |", "|---|---|---|---|"]
    for requirement_status in statuses:
        # req_id and status were validated by the models (a fixed pattern and a fixed list),
        # so they need no escaping; reason and diff_quote are free text from the model.
        evidence = ""
        if requirement_status.diff_quote is not None:
            evidence = make_table_cell(requirement_status.diff_quote)
        lines.append(
            f"| {requirement_status.req_id} | {requirement_status.status} "
            f"| {make_table_cell(requirement_status.reason)} | {evidence} |"
        )
    return lines


def render_document_section(document_check: DocumentCheckResult) -> str:
    """Return one PRD's part of the comment: status table, undocumented behaviour, MISSING items."""
    check_result = document_check.check_result
    table_statuses = [item for item in check_result.statuses if item.status != "MISSING"]
    missing_statuses = [item for item in check_result.statuses if item.status == "MISSING"]

    # The path comes from a config file in the repository, so it is made safe like model text.
    lines = [f"#### PRD: {make_list_item(document_check.document_name)}", ""]
    if table_statuses:
        lines.extend(render_status_table(table_statuses))
    elif not missing_statuses:
        lines.append("No requirements were checked.")

    lines.extend(["", "##### Undocumented behaviour", ""])
    if check_result.undocumented_behaviour:
        for behaviour in check_result.undocumented_behaviour:
            lines.append(f"- {make_list_item(behaviour)}")
    else:
        lines.append("None found.")

    if missing_statuses:
        lines.extend(["", "##### Not implemented in this diff", "", MISSING_SECTION_NOTE, ""])
        for requirement_status in missing_statuses:
            lines.append(
                f"- {requirement_status.req_id}: {make_list_item(requirement_status.reason)}"
            )
    return "\n".join(lines)


def render_pull_request_comment(
    document_checks: Sequence[DocumentCheckResult],
    # "*": the arguments below are all text, so they are passed by name and cannot swap places.
    *,
    head_sha: str,
    run_id: str,
    provider: str,
    model: str,
    cost_usd: float | None,
) -> str:
    """Return the Markdown body of the PR comment: marker, one section per PRD, footer."""
    sections = "\n\n".join(render_document_section(check) for check in document_checks)
    main_part = f"{PULL_REQUEST_COMMENT_MARKER}\n### PRDrift: PRD check\n\n{sections}"
    # The commit tells a reader when a newer push has made this comment out of date. head_sha,
    # run_id, provider and model are ours, not the model's, so they go in as they are.
    footer = (
        f"<sub>PRDrift · commit `{head_sha[:SHORT_COMMIT_SHA_CHARACTERS]}` · run `{run_id}` · "
        f"{provider}/{model} · {format_cost(cost_usd, provider, model)}</sub>"
    )
    return cut_to_comment_limit(main_part, footer, run_id)


def render_problem_comment(problem: str, run_id: str) -> str:
    """Return the PR comment that says why no check ran; the problem text is made safe."""
    # The text may quote a config file from the repository, so it is untrusted too.
    items = [f"- {make_list_item(line)}" for line in problem.splitlines() if line.strip()]
    main_part = "\n".join([PULL_REQUEST_COMMENT_MARKER, "### PRDrift: check not run", "", *items])
    footer = f"<sub>PRDrift · run `{run_id}`</sub>"
    return cut_to_comment_limit(main_part, footer, run_id)
