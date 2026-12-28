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

The result fingerprint tells whether a new comment says something new (F-14, ADR-0020): a changed
result moves to the bottom of the PR conversation, the same result only updates the comment.

Below the sections, the living checklist of each checked document is folded into a <details>
section (F-45, ADR-0010). It shows every PR of the document, so it changes when another PR is
checked: it is left out of the fingerprint, and it is the first thing cut from a comment that is
too long.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from prdrift.domain.cost import EmbeddingCost, format_cost, format_embedding_cost
from prdrift.domain.models import (
    DocumentCheckResult,
    Requirement,
    RequirementReview,
    RequirementStatus,
)
from prdrift.domain.snapshot import compute_sha256
from prdrift.domain.unread_files import split_not_verified_reason

# Hidden in the rendered comment; the publisher finds our comment by it on the next run.
PULL_REQUEST_COMMENT_MARKER = "<!-- prdrift -->"
# The diff alone cannot tell "forgotten" from "planned for a later PR", so the text says both and
# blames nobody (PRD OQ-9).
MISSING_SECTION_NOTE = (
    "The changed code does not implement these requirements yet. They may be forgotten or planned "
    "for a later PR. This is not an error and does not block the merge."
)
# Above the NOT_VERIFIED items (ADR-0015): the check read only part of the PR, so it says so.
NOT_VERIFIED_SECTION_NOTE = (
    "PRDrift did not find these requirements in the files it read, and they may be implemented "
    "in files it left out, for example paths in ignored\\_paths, scenes and prefabs, files GitHub "
    "sent without a patch, files beyond GitHub's list of 3000, files too large or not UTF-8 at the "
    "head commit of a PR checked on retrieved code. A person should look; this is not "
    "reported as drift."
)
# Our own text, so "_" is escaped by hand: GitHub shows "PRDRIFT_STORAGE".
NOT_APPROVED_NOTE = (
    "Checked against a requirement list that nobody approved: this PRDrift server keeps no "
    "approvals (PRDRIFT\\_STORAGE=files)."
)
NOTHING_ACCEPTED_NOTE = "Not checked: no requirement of this document is accepted yet."
ALL_REJECTED_NOTE = (
    "Not checked: every requirement of this document is marked as not a requirement."
)
NO_QUOTE_FOUND_NOTE = (
    "Not checked: the PRD does not have the quote of any requirement that is left to check."
)
# Above the requirements whose quote is not in the PRD (PRD F-09).
UNGROUNDED_SECTION_NOTE = (
    "the sentence the AI quoted is not in the PRD word for word. The AI shortened it or invented "
    "the requirement, so it cannot be accepted. PRDrift reads the next version of the document "
    "anew."
)
# Above the sections when the branch links a Jira card: the documents linked by paths are not
# checked then, and a reviewer must see it (the branch name is written by the PR author, R-17).
SKIPPED_DOCUMENTS_NOTE = (
    "Not checked in this pull request, because the branch links Jira card {key}: {names} "
    "(linked by paths in .prdrift.yml). A branch without the card key is checked against them."
)
# Under the heading when the secret filter masked values in the diff (PRD NFR-6). Neither the values
# nor their places are named: a public PR comment must not point readers to a leaked key.
MASKED_SECRETS_NOTE = "{count} {secrets} masked in the diff before analysis."
# Under the heading when the secret filter left whole files out; their paths are in the PR anyway.
SECRET_STORES_NOTE = "Skipped as secret stores, never sent for analysis: {paths}."
# Under the heading when the PR is over the size cap (ADR-0025): each requirement had its own call on
# the code the search found for it. The model name goes in backticks: "cloudflare:@cf/..." would
# otherwise be read by GitHub as a mention of "@cf".
RETRIEVED_CODE_NOTE = (
    "This diff has {diff_characters} characters, more than the {max_diff_characters} one check "
    "reads, so each requirement was checked in its own call on the {chunk_count} parts of the "
    "changed files nearest to it, found by `{search_model}`."
)
# Under "Undocumented behaviour" of a section checked that way: no call saw the whole change.
UNDOCUMENTED_NOT_JUDGED_NOTE = (
    "Not judged for this pull request: each requirement was checked on its own code, and no call "
    "saw the whole change."
)
# Under the heading of a Jira card's section (PRD F-05): a person reads the list before it counts.
TASK_SOURCE_NOTE = (
    "Requirements AI-extracted from the 'Done when' section of the card, not written by a human."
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
# The parts of our comment that change on every run even when the result does not: the run id
# (footer and cut note) and the cost at the end of the footer. Model text cannot match them: its
# backticks get a backslash and its "<" becomes "&lt;".
RUN_ID_PATTERN = re.compile(r"run `[^`\n]*`")
COST_PATTERN = re.compile(r" · cost [^\n]*</sub>")
# Room kept free for the run ids and the cost words when a long comment is cut. The cut point is
# found without them, so the same result is cut at the same place on every run and keeps its
# fingerprint. Two run ids of 32 characters, the longest cost words, two embedding models and the
# check calls of a PR over the size cap take about 320.
RUN_DETAILS_RESERVE = 400
# Hidden around the checklist sections, so the fingerprint can leave them out. Untrusted text can
# never hold them: its "<" becomes "&lt;". Neither contains PULL_REQUEST_COMMENT_MARKER.
CHECKLIST_START_MARKER = "<!-- prdrift-checklist -->"
CHECKLIST_END_MARKER = "<!-- /prdrift-checklist -->"
# Every section starts with the blank line that separates it from the text above it. That line
# is removed with the section: otherwise the same result with and without a checklist (a read
# that failed once, a comment from before checklists) would get two fingerprints.
CHECKLIST_PATTERN = re.compile(
    re.escape(f"\n\n{CHECKLIST_START_MARKER}") + ".*?" + re.escape(CHECKLIST_END_MARKER),
    re.DOTALL,
)


@dataclass(frozen=True)
class RetrievedCodeSummary:
    """How a PR over the size cap was checked, for its comment (ADR-0025, decision 5)."""

    diff_characters: int
    max_diff_characters: int
    chunks_per_requirement: int
    search_model: str
    # The check calls this run made and the answers the exact cache gave instead. They change from
    # run to run for the same result, so they go into the footer after the cost.
    made_call_count: int
    cached_answer_count: int


@dataclass(frozen=True)
class ChecklistSection:
    """The living checklist of one document, rendered, and the line that replaces it when cut."""

    markdown: str
    cut_note: str


def remove_comment_marker(text: str) -> str:
    """Remove every copy of the comment marker, also one that a first removal puts together."""
    # One pass is not enough: removing the inner marker from "<!-- pr<!-- prdrift -->drift -->"
    # leaves a new marker behind.
    while PULL_REQUEST_COMMENT_MARKER in text:
        text = text.replace(PULL_REQUEST_COMMENT_MARKER, "")
    return text


def remove_run_details(text: str) -> str:
    """Return our comment text without the run ids and the cost, which change on every run."""
    stable_text = RUN_ID_PATTERN.sub("run", text)
    return COST_PATTERN.sub("</sub>", stable_text)


def make_result_fingerprint(body: str) -> str:
    """Return the sha256 of a comment body without its run id, cost and checklists (ADR-0020).

    A new head, status, decision message or waiting list gives a new fingerprint; a cache hit on
    the same head gives the same one, because only the run id and the cost differ. The checklist
    sections are left out: a change made only by another PR updates this comment in place and
    does not move it to the bottom of the conversation.
    """
    stable_text = CHECKLIST_PATTERN.sub("", remove_run_details(body))
    return compute_sha256(stable_text.encode("utf-8"))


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


def is_within_comment_limit(main_part: str, footer: str) -> bool:
    """Say whether main part and footer fit in one comment, counted without run id and cost."""
    room_without_run_details = MAX_COMMENT_CHARACTERS - RUN_DETAILS_RESERVE
    stable_footer_length = len(remove_run_details(footer))
    return len(main_part) + len("\n\n") + stable_footer_length <= room_without_run_details


def cut_to_comment_limit(main_part: str, footer: str, run_id: str) -> str:
    """Join main part and footer; if too long, cut the main part, never the footer (PRD F-14).

    The lengths are counted without the run id and the cost: otherwise a cache hit, whose cost
    words are shorter, would cut the same result at another place and give it a new fingerprint.
    """
    if is_within_comment_limit(main_part, footer):
        return f"{main_part}\n\n{footer}"
    room_without_run_details = MAX_COMMENT_CHARACTERS - RUN_DETAILS_RESERVE
    stable_footer_length = len(remove_run_details(footer))
    note = f"\n\n_Comment cut to {MAX_COMMENT_CHARACTERS} characters; run `{run_id}` has the rest._"
    room_for_main_part = (
        room_without_run_details
        - len(remove_run_details(note))
        - stable_footer_length
        - len("\n\n")
    )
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


def count_requirements(count: int) -> str:
    """Return "1 requirement" or "3 requirements"."""
    if count == 1:
        return "1 requirement"
    else:
        return f"{count} requirements"


def render_requirement_text(requirement: Requirement) -> str:
    """Return "REQ-003: text" as one safe line; the text comes from the model."""
    return f"{requirement.req_id}: {make_list_item(requirement.text)}"


def describe_flags(requirement: Requirement) -> str:
    """Return "functional, critical, ambiguous: why" for one requirement."""
    flags: list[str] = [requirement.category]
    if requirement.critical:
        flags.append("critical")
    if requirement.ambiguous:
        flags.append("ambiguous")
    if requirement.phase > 1:
        flags.append(f"phase {requirement.phase}")
    return ", ".join(flags)


def render_requirement_to_judge(label: str, requirement: Requirement) -> list[str]:
    """Return a list item a PM can judge: text, flags, and the PRD sentence it was read from."""
    lines = [f"- {label} {render_requirement_text(requirement)} ({describe_flags(requirement)})"]
    # Indented: the quote stays inside the list item. The PRD text is untrusted too.
    lines.append(f'  PRD: "{make_list_item(requirement.quote)}"')
    lines.extend(render_ambiguity_reason(requirement))
    return lines


def render_ambiguity_reason(requirement: Requirement) -> list[str]:
    """Return the indented "Why ambiguous" line, or no line when there is nothing to say."""
    if requirement.ambiguous and requirement.ambiguity_reason:
        # The reason comes from the model: escaped like every other model text.
        return [f"  Why ambiguous: {make_list_item(requirement.ambiguity_reason)}"]
    return []


def describe_changes(before: Requirement, after: Requirement) -> str:
    """Return what the new reading changes: "text, critical: no → yes", or the new text."""
    changes = []
    for field_name in ("category", "critical", "ambiguous", "phase"):
        old_value = getattr(before, field_name)
        new_value = getattr(after, field_name)
        if old_value != new_value:
            changes.append(f"{field_name}: {format_value(old_value)} → {format_value(new_value)}")
    if before.text != after.text:
        changes.insert(0, f"text: {make_list_item(after.text)}")
    if not changes:
        # Only the quote marks differ (for example bold text in the PRD).
        return "the same reading with another quote formatting"
    return "; ".join(changes)


def format_value(value: object) -> str:
    """Return a flag value for people: yes or no instead of True or False."""
    if value is True:
        return "yes"
    if value is False:
        return "no"
    return str(value)


def render_decision_examples(safe_name: str, waiting: list[Requirement]) -> str:
    """Return the commands a PM can copy, with ids that really wait (review of DRIFT-15)."""
    first_id = waiting[0].req_id
    if len(waiting) == 1:
        return (
            f"To accept it, comment **/drift approve {safe_name}**; if it is not a requirement, "
            f"**/drift reject {safe_name} {first_id} {{reason}}**."
        )
    return (
        f"To accept them all, comment **/drift approve {safe_name}**; only some of them, "
        f"**/drift approve {safe_name} {first_id}**; what is not a requirement, "
        f"**/drift reject {safe_name} {first_id} {{reason}}**."
    )


def render_waiting_requirements(
    document_name: str, version_number: int, review: RequirementReview
) -> list[str]:
    """Return the lines that ask the PM about new requirements and show what to look at."""
    safe_name = make_list_item(document_name)
    waiting = review.waiting
    lines = ["", "##### Waiting for the PM", ""]
    if waiting:
        lines.append(
            f"Version {version_number}: {count_requirements(len(waiting))} waiting for a "
            f"decision, not checked yet. {render_decision_examples(safe_name, waiting)}"
        )
        summary = "Requirements to decide on"
    else:
        # Only new readings or lost ones: nothing to decide, only something to look at.
        summary = "Requirements to look at"
    # Folded: a first version can hold dozens of requirements, and the statuses come first.
    lines.extend(["", f"<details><summary>{summary}</summary>", ""])
    for requirement in review.new:
        lines.extend(render_requirement_to_judge("New", requirement))
    for reading in review.new_readings:
        before, after = reading.before, reading.after
        lines.append(
            f"- New reading of {before.req_id} ({describe_changes(before, after)}): the accepted "
            f"reading is still checked; to use the new one, comment "
            f"**/drift approve {safe_name} {after.req_id}**."
        )
        # "ambiguous: no → yes" alone does not let the PM decide: they need to know what is
        # unclear (found on a live PR after a change of model).
        lines.extend(render_ambiguity_reason(after))
    for requirement in review.lost:
        lines.append(
            f"- Lost {render_requirement_text(requirement)} (still checked as accepted: the PRD "
            "still has its sentence, but the new extraction dropped it)"
        )
    lines.extend(["", "</details>"])
    return lines


def render_ungrounded_requirements(document_check: DocumentCheckResult) -> list[str]:
    """Return the part about requirements whose quote is not in the PRD, or nothing without any."""
    ungrounded = document_check.ungrounded
    if not ungrounded:
        return []
    summary = f"{count_requirements(len(ungrounded))} not checked: {UNGROUNDED_SECTION_NOTE}"
    # File storage keeps no decisions, so there is no command to offer.
    if document_check.is_approval_kept:
        safe_name = make_list_item(document_check.document_name)
        summary += (
            " To stop listing one that is not a requirement, comment "
            f"**/drift reject {safe_name} {ungrounded[0].req_id} {{reason}}**."
        )
    lines = ["", "##### Quote not in the PRD", "", summary, ""]
    lines.extend(["<details><summary>Requirements without a PRD sentence</summary>", ""])
    for requirement in ungrounded:
        lines.append(f"- {render_requirement_text(requirement)} ({describe_flags(requirement)})")
        # Never "PRD:", as for a waiting requirement: this sentence is the model's own.
        lines.append(f'  Not in the PRD: "{make_list_item(requirement.quote)}"')
    lines.extend(["", "</details>"])
    return lines


def describe_requirement_source(document_check: DocumentCheckResult) -> str | None:
    """Return the line that says which requirements the check used, or None."""
    review = document_check.review
    if document_check.check_result is None:
        has_waiting = review is not None and bool(review.waiting)
        if document_check.ungrounded and not has_waiting:
            return NO_QUOTE_FOUND_NOTE
        if review is not None and review.not_a_requirement and not has_waiting:
            return ALL_REJECTED_NOTE
        return NOTHING_ACCEPTED_NOTE
    if not document_check.is_approval_kept:
        return NOT_APPROVED_NOTE
    if review is None or document_check.version_number is None:
        return None
    checked = count_requirements(len(review.checked))
    return f"Checked {checked} of version {document_check.version_number}, accepted by the PM."


def render_review_lines(document_check: DocumentCheckResult) -> list[str]:
    """Return the "Waiting for the PM" part of a section, or nothing when nobody has to decide."""
    review = document_check.review
    version_number = document_check.version_number
    if review is None or version_number is None or not review.has_questions:
        return []
    return render_waiting_requirements(document_check.document_name, version_number, review)


def render_section_heading(document_check: DocumentCheckResult) -> list[str]:
    """Return the heading of one section: the PRD, or the Jira card with its version (R-17)."""
    if document_check.task_key is None:
        # The path comes from a config file in the repository, so it is made safe like model text.
        return [f"#### PRD: {make_list_item(document_check.document_name)}", ""]
    # The key comes from the branch name, which the PR author writes: made safe too. The reviewer
    # sees which card and which version were used, so a wrong key in a branch is noticed.
    heading = f"#### Jira card: {make_list_item(document_check.task_key)}"
    if document_check.version_number is not None:
        heading += f", version {document_check.version_number}"
    return [heading, "", TASK_SOURCE_NOTE, ""]


def render_document_section(document_check: DocumentCheckResult) -> str:
    """Return one PRD's part of the comment: table, undocumented behaviour, MISSING, NOT_VERIFIED."""
    lines = render_section_heading(document_check)
    requirement_source = describe_requirement_source(document_check)
    if requirement_source is not None:
        lines.extend([requirement_source, ""])

    check_result = document_check.check_result
    if check_result is None:
        lines.extend(render_review_lines(document_check))
        lines.extend(render_ungrounded_requirements(document_check))
        return "\n".join(lines).rstrip()

    listed_statuses = ("MISSING", "NOT_VERIFIED")
    table_statuses = [item for item in check_result.statuses if item.status not in listed_statuses]
    missing_statuses = [item for item in check_result.statuses if item.status == "MISSING"]
    not_verified_statuses = [
        item for item in check_result.statuses if item.status == "NOT_VERIFIED"
    ]
    if table_statuses:
        lines.extend(render_status_table(table_statuses))
    elif not missing_statuses and not not_verified_statuses:
        lines.append("No requirements were checked.")

    lines.extend(["", "##### Undocumented behaviour", ""])
    # On retrieved code the list holds only reports of text addressed to an AI reviewer.
    for behaviour in check_result.undocumented_behaviour:
        lines.append(f"- {make_list_item(behaviour)}")
    if document_check.is_checked_on_retrieved_code:
        lines.append(UNDOCUMENTED_NOT_JUDGED_NOTE)
    elif not check_result.undocumented_behaviour:
        lines.append("None found.")

    if missing_statuses:
        lines.extend(["", "##### Not implemented in this diff", "", MISSING_SECTION_NOTE, ""])
        for requirement_status in missing_statuses:
            lines.append(
                f"- {requirement_status.req_id}: {make_list_item(requirement_status.reason)}"
            )
    if not_verified_statuses:
        lines.extend(render_not_verified_items(not_verified_statuses))
    lines.extend(render_review_lines(document_check))
    lines.extend(render_ungrounded_requirements(document_check))
    return "\n".join(lines)


def render_not_verified_items(not_verified_statuses: list[RequirementStatus]) -> list[str]:
    """Return the NOT_VERIFIED section: each requirement with its reason and its unread files.

    When every requirement names the same files, they are shown once above the list: 10 paths
    repeated for 20 requirements would bury the reasons. The files depend on the requirement's
    category, so they may differ; then each requirement is followed by its own files.
    """
    reason_parts: list[tuple[str, str, str | None]] = []
    unread_texts: list[str] = []
    for requirement_status in not_verified_statuses:
        model_reason, unread_text = split_not_verified_reason(requirement_status.reason)
        reason_parts.append((requirement_status.req_id, model_reason, unread_text))
        if unread_text is not None and unread_text not in unread_texts:
            unread_texts.append(unread_text)
    lines = [
        "",
        "##### Not verified: files PRDrift did not read",
        "",
        NOT_VERIFIED_SECTION_NOTE,
        "",
    ]
    # File paths come from the PR author: made safe like every other untrusted text.
    if len(unread_texts) == 1:
        lines.extend([f"Why not verified: {make_list_item(unread_texts[0])}", ""])
    for req_id, model_reason, unread_text in reason_parts:
        lines.append(f"- {req_id}: {make_list_item(model_reason)}")
        if len(unread_texts) > 1 and unread_text is not None:
            lines.append(f"  - Why not verified: {make_list_item(unread_text)}")
    return lines


def render_pull_request_comment(
    document_checks: Sequence[DocumentCheckResult],
    # "*": the arguments below are all text, so they are passed by name and cannot swap places.
    *,
    head_sha: str,
    run_id: str,
    provider: str,
    model: str,
    cost_usd: float | None,
    embedding_costs: Sequence[EmbeddingCost] = (),
    decision_message: str | None = None,
    task_key: str | None = None,
    skipped_document_names: Sequence[str] = (),
    checklist_sections: Sequence[ChecklistSection] = (),
    masked_secret_count: int = 0,
    secret_store_paths: Sequence[str] = (),
    retrieved_code_summary: RetrievedCodeSummary | None = None,
) -> str:
    """Return the Markdown body of the PR comment: marker, one section per PRD, footer.

    decision_message is the answer to /drift approve or /drift reject, shown above the sections.
    skipped_document_names are the documents linked by paths that the Jira card task_key replaced.
    checklist_sections come after the sections, one per document with an approved list.
    cost_usd is the cost of the LLM calls; embedding_costs, one per embedding model the run used,
    are shown after it on their own (ADR-0023 point 8). masked_secret_count and secret_store_paths
    say what the secret filter kept from the model. retrieved_code_summary, for a PR over the size
    cap, says how it was checked under the heading and how many calls it took in the footer.
    """
    sections = "\n\n".join(render_document_section(check) for check in document_checks)
    heading = f"{PULL_REQUEST_COMMENT_MARKER}\n### PRDrift: PRD check\n\n"
    if decision_message is not None:
        # The message holds a document name from the comment, so it is made safe.
        heading += f"{make_list_item(decision_message)}\n\n"
    if task_key is not None and skipped_document_names:
        # The key comes from the branch name and the names from .prdrift.yml: made safe too.
        skipped_note = SKIPPED_DOCUMENTS_NOTE.format(
            key=task_key, names=", ".join(skipped_document_names)
        )
        heading += f"{make_list_item(skipped_note)}\n\n"
    heading += render_secret_filter_notes(masked_secret_count, secret_store_paths)
    if retrieved_code_summary is not None:
        heading += f"{render_retrieved_code_note(retrieved_code_summary)}\n\n"
    main_part = f"{heading}{sections}"
    # The commit tells a reader when a newer push has made this comment out of date. head_sha,
    # run_id, provider and model are ours, not the model's, so they go in as they are; the model
    # in backticks, because GitHub reads the "@cf" of a Cloudflare model as a mention.
    footer = (
        f"<sub>PRDrift · commit `{head_sha[:SHORT_COMMIT_SHA_CHARACTERS]}` · run `{run_id}` · "
        f"`{provider}/{model}` · {format_cost(cost_usd, provider, model)}"
    )
    for embedding_cost in embedding_costs:
        footer += f" · {format_embedding_cost(embedding_cost)}"
    if retrieved_code_summary is not None:
        footer += f" · {describe_check_calls(retrieved_code_summary)}"
    footer += "</sub>"
    if checklist_sections:
        full_checklists = render_checklist_sections(checklist_sections, is_cut=False)
        with_checklists = f"{main_part}\n\n{full_checklists}"
        cut_checklists = render_checklist_sections(checklist_sections, is_cut=True)
        with_cut_notes = f"{main_part}\n\n{cut_checklists}"
        # The checklists go first, so the statuses of this PR are never cut for them.
        if is_within_comment_limit(with_checklists, footer):
            main_part = with_checklists
        elif is_within_comment_limit(with_cut_notes, footer):
            main_part = with_cut_notes
        # Otherwise not even the notes fit, and they are left out: cut_to_comment_limit() would
        # cut into them, and half a "<!--" marker hides the rest of the comment on GitHub.
    return cut_to_comment_limit(main_part, footer, run_id)


def render_retrieved_code_note(summary: RetrievedCodeSummary) -> str:
    """Return the line that says the PR was checked on retrieved code, one call per requirement."""
    # Our own numbers and model name, not the model's text: no escaping is needed.
    note = RETRIEVED_CODE_NOTE.format(
        diff_characters=summary.diff_characters,
        max_diff_characters=summary.max_diff_characters,
        chunk_count=summary.chunks_per_requirement,
        search_model=summary.search_model,
    )
    return f"- {note}"


def describe_check_calls(summary: RetrievedCodeSummary) -> str:
    """Return "3 check calls, 2 answers from the cache" for the footer of a PR over the size cap."""
    if summary.made_call_count == 1:
        calls = "1 check call"
    else:
        calls = f"{summary.made_call_count} check calls"
    if summary.cached_answer_count == 1:
        answers = "1 answer from the cache"
    else:
        answers = f"{summary.cached_answer_count} answers from the cache"
    return f"{calls}, {answers}"


def render_secret_filter_notes(masked_secret_count: int, secret_store_paths: Sequence[str]) -> str:
    """Return the lines that say what the secret filter kept from the model, or "" for nothing."""
    notes = ""
    if masked_secret_count > 0:
        if masked_secret_count == 1:
            secrets = "secret was"
        else:
            secrets = "secrets were"
        masked_note = MASKED_SECRETS_NOTE.format(count=masked_secret_count, secrets=secrets)
        notes += f"{make_list_item(masked_note)}\n\n"
    if secret_store_paths:
        # The paths come from the PR author's diff: made safe like any untrusted text.
        stores_note = SECRET_STORES_NOTE.format(paths=", ".join(secret_store_paths))
        notes += f"{make_list_item(stores_note)}\n\n"
    return notes


def render_checklist_sections(sections: Sequence[ChecklistSection], is_cut: bool) -> str:
    """Return every checklist section, or the line that replaces each one, between the markers."""
    if is_cut:
        parts = [section.cut_note for section in sections]
    else:
        parts = [section.markdown for section in sections]
    return "\n\n".join(
        f"{CHECKLIST_START_MARKER}\n{part}\n{CHECKLIST_END_MARKER}" for part in parts
    )


def render_decision_comment(decision_message: str, run_id: str, no_result_reason: str) -> str:
    """Return the PR comment that only answers a decision command.

    no_result_reason is our own sentence that says why the comment shows no check.
    """
    main_part = "\n".join(
        [
            PULL_REQUEST_COMMENT_MARKER,
            # Not "decision recorded": the message may say that nothing was decided (a wrong id).
            "### PRDrift: answer to a decision command",
            "",
            make_list_item(decision_message),
            "",
            no_result_reason,
        ]
    )
    footer = f"<sub>PRDrift · run `{run_id}`</sub>"
    return cut_to_comment_limit(main_part, footer, run_id)


def render_problem_comment(problem: str, run_id: str, decision_message: str | None = None) -> str:
    """Return the PR comment that says why no check ran; the problem text is made safe.

    decision_message is the answer to a decision command that was stored before the problem was
    found: the person must still see that their decision counts.
    """
    # The text may quote a config file from the repository, so it is untrusted too.
    items = [f"- {make_list_item(line)}" for line in problem.splitlines() if line.strip()]
    heading = [PULL_REQUEST_COMMENT_MARKER, "### PRDrift: check not run", ""]
    if decision_message is not None:
        heading.extend([make_list_item(decision_message), ""])
    main_part = "\n".join([*heading, *items])
    footer = f"<sub>PRDrift · run `{run_id}`</sub>"
    return cut_to_comment_limit(main_part, footer, run_id)
