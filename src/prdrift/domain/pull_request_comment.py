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

from prdrift.domain.models import CheckResult

# Hidden in the rendered comment; the publisher finds our comment by it on the next run.
PULL_REQUEST_COMMENT_MARKER = "<!-- prdrift -->"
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


def format_cost(cost_usd: float | None) -> str:
    """Return the run's cost for the footer, or "cost unknown" when the ledger has no price."""
    if cost_usd is None:
        return "cost unknown"
    return f"cost ${cost_usd:.4f}"


def cut_to_comment_limit(main_part: str, footer: str, run_id: str) -> str:
    """Join main part and footer; if too long, cut the main part, never the footer (PRD F-14)."""
    body = f"{main_part}\n\n{footer}"
    if len(body) <= MAX_COMMENT_CHARACTERS:
        return body
    note = f"\n\n_Comment cut to {MAX_COMMENT_CHARACTERS} characters; run `{run_id}` has the rest._"
    room_for_main_part = MAX_COMMENT_CHARACTERS - len(note) - len(footer) - len("\n\n")
    return f"{main_part[:room_for_main_part]}{note}\n\n{footer}"


def render_pull_request_comment(
    check_result: CheckResult, run_id: str, model_name: str, cost_usd: float | None
) -> str:
    """Return the Markdown body of the PR comment: marker, status table, extras, footer."""
    lines = [PULL_REQUEST_COMMENT_MARKER, "### PRDrift: PRD check", ""]

    if check_result.statuses:
        lines.append("| REQ-ID | Status | Reason | Evidence |")
        lines.append("|---|---|---|---|")
        for requirement_status in check_result.statuses:
            # req_id and status were validated by the models (a fixed pattern and a fixed list),
            # so they need no escaping; reason and diff_quote are free text from the model.
            evidence = ""
            if requirement_status.diff_quote is not None:
                evidence = make_table_cell(requirement_status.diff_quote)
            lines.append(
                f"| {requirement_status.req_id} | {requirement_status.status} "
                f"| {make_table_cell(requirement_status.reason)} | {evidence} |"
            )
    else:
        lines.append("No requirements were checked.")

    lines.extend(["", "#### Undocumented behaviour", ""])
    if check_result.undocumented_behaviour:
        for behaviour in check_result.undocumented_behaviour:
            lines.append(f"- {make_list_item(behaviour)}")
    else:
        lines.append("None found.")

    # run_id and model_name are ours, not the model's, so they go in as they are.
    footer = f"<sub>PRDrift · run `{run_id}` · {model_name} · {format_cost(cost_usd)}</sub>"
    return cut_to_comment_limit("\n".join(lines), footer, run_id)
