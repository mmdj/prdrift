"""Grounding check: every quote from the model must exist word for word in the source text.

A quote of code may leave out whole lines in the middle; the lines it keeps must be real.

Pure functions, no I/O. This is the cheap, deterministic check that catches invented quotes.
"""

from prdrift.domain.code_chunks import split_into_lines
from prdrift.domain.models import CheckResult, Requirement, RequirementStatus
from prdrift.domain.requirements import normalise_quote

# Statuses that claim something about the code; such a claim needs a quote from the diff.
STATUSES_THAT_NEED_A_QUOTE = ("DONE", "CONTRADICTED")
# A quote line that only marks left-out code; normalise_quote() turns the one-character form into it.
ELLIPSIS_LINE = "..."


def is_quote_in_source(quote: str, source_text: str) -> bool:
    """Return True if the quote appears in the source text.

    Differences that normalise_quote() folds (whitespace, letter case, typography, paired Markdown
    marks) are ignored; any other change of a letter is not.
    """
    # Models often lower the first letter of a quote ("The discount" → "the discount") or drop
    # the ** around a bold word; that is not an invented quote. The same function makes the
    # quote key, so a quote that passes this check also keeps its identity.
    return is_clean_quote_in_source(normalise_quote(quote), normalise_quote(source_text))


def is_clean_quote_in_source(clean_quote: str, clean_source: str) -> bool:
    """Return True if the quote appears in the source; both are in normalise_quote() form."""
    # An empty string is "in" any text, so an empty quote must fail explicitly.
    return bool(clean_quote) and clean_quote in clean_source


def find_ungrounded_ids(requirements: list[Requirement], source_text: str) -> list[str]:
    """Return the ids of requirements whose quote is not found in the source text."""
    # Once for all quotes: normalising a long PRD takes milliseconds, and it can have hundreds.
    clean_source = normalise_quote(source_text)
    return [
        requirement.req_id
        for requirement in requirements
        if not is_clean_quote_in_source(normalise_quote(requirement.quote), clean_source)
    ]


def separate_ungrounded(
    requirements: list[Requirement], source_text: str
) -> tuple[list[Requirement], list[Requirement]]:
    """Return the requirements whose quote is in the source text, then those whose quote is not."""
    ungrounded_ids = set(find_ungrounded_ids(requirements, source_text))
    grounded = [item for item in requirements if item.req_id not in ungrounded_ids]
    ungrounded = [item for item in requirements if item.req_id in ungrounded_ids]
    return grounded, ungrounded


def remove_diff_markers(diff: str) -> str:
    """Return the diff with the leading '+', '-' or space of every line removed.

    The model quotes code without these markers (prompt rule 2), so a quote that spans two lines
    is found only after they are gone.
    """
    lines = []
    for line in split_into_lines(diff):
        if line.startswith(("+", "-", " ")):
            line = line[1:]
        lines.append(line)
    return "\n".join(lines)


def remove_deleted_lines(diff: str) -> str:
    """Return the diff without its deleted ('-') lines: only the code as it is after the change.

    Only "\\n" ends a line, as for git. str.splitlines() would also cut a deleted line at a form
    feed, and its second half, with no "-" in front, would count as code that is still there.
    """
    return "\n".join(line for line in split_into_lines(diff) if not line.startswith("-"))


def split_diff_into_files(diff_code: str) -> list[str]:
    """Return the diff cut into one text per file, at every "diff --git" header line.

    Text before the first header (or a diff with no header at all) is its own part.
    """
    files: list[list[str]] = [[]]
    for line in split_into_lines(diff_code):
        if line.startswith("diff --git ") and files[-1]:
            files.append([])
        files[-1].append(line)
    return ["\n".join(file_lines) for file_lines in files]


def are_lines_in_order(quote_lines: list[str], code: str) -> bool:
    """Return True if every quote line is inside a code line, each one below the one before.

    Both sides are compared in normalise_quote() form; quote_lines must already be in it.
    """
    code_lines = [normalise_quote(line) for line in split_into_lines(code)]
    next_code_index = 0
    for quote_line in quote_lines:
        # Look for this quote line only below the code line the previous quote line matched.
        while next_code_index < len(code_lines) and quote_line not in code_lines[next_code_index]:
            next_code_index += 1
        if next_code_index == len(code_lines):
            return False
        next_code_index += 1
    return True


def is_code_quote_in_diff(quote: str, diff_code: str) -> bool:
    """Return True if the quote is in the diff code, whole or with some lines left out.

    Models quoting several lines of code often skip a line in the middle (a log call, a comment,
    a docstring line) or write "..." for it. The code they quote is still real, so a quote also
    counts when its lines appear in the same order inside one file of the diff. Every line must
    still be real code: "Client(...)" inside a line is not found.
    """
    quote_lines = []
    for line in split_into_lines(quote):
        clean_line = normalise_quote(line)
        if clean_line and clean_line != ELLIPSIS_LINE:
            quote_lines.append(clean_line)
    # A quote of only "..." lines quotes no code, also when the diff has a "..." of its own.
    if not quote_lines:
        return False
    if is_quote_in_source(quote, diff_code):
        return True
    return any(
        are_lines_in_order(quote_lines, file_code) for file_code in split_diff_into_files(diff_code)
    )


def find_quote_problem(
    requirement_status: RequirementStatus, whole_diff_code: str, code_after_change: str
) -> str | None:
    """Return why a DONE or CONTRADICTED quote does not prove its status, or None if it does."""
    status = requirement_status.status
    # A DONE or CONTRADICTED claim is a claim about code, so the code must be in the diff.
    if not requirement_status.diff_quote:
        return f"{status} without a diff_quote"
    if status == "DONE":
        # Deleted code cannot prove that something is done.
        if not is_code_quote_in_diff(requirement_status.diff_quote, code_after_change):
            return "DONE quote not found in the code after the change"
        return None
    if not is_code_quote_in_diff(requirement_status.diff_quote, whole_diff_code):
        return f"{status} quote not found in the diff"
    return None


def find_status_problems(
    requirements: list[Requirement], check_result: CheckResult, diff: str
) -> dict[str, str]:
    """Return req_id → reason for every status that must not be shown as a fact (PRD F-09).

    Problems: a requirement without a status, two statuses for one requirement, a status for a
    requirement that does not exist, and DONE / CONTRADICTED without a quote found in the diff.
    A DONE quote must come from the code after the change; a CONTRADICTED quote may also be a
    deleted line, because deleting the right code breaks a requirement too.
    A code quote may leave out lines in the middle (is_code_quote_in_diff).
    Known limit: a very short quote such as "=" is found almost anywhere. Checks of file paths and
    line ranges are planned (M7, F-09). Code is compared with the same normalise_quote() as PRD
    text, so paired "_" or "*" around a name are ignored too: "self.rate" is found in "self._rate_".
    """
    known_ids = {requirement.req_id for requirement in requirements}
    whole_diff_code = remove_diff_markers(diff)
    code_after_change = remove_diff_markers(remove_deleted_lines(diff))
    problems: dict[str, str] = {}
    seen_ids: set[str] = set()

    for requirement_status in check_result.statuses:
        req_id = requirement_status.req_id
        if req_id not in known_ids:
            problems[req_id] = "status for a requirement that does not exist"
        elif req_id in seen_ids:
            problems[req_id] = "more than one status for this requirement"
        elif requirement_status.status in STATUSES_THAT_NEED_A_QUOTE:
            quote_problem = find_quote_problem(
                requirement_status, whole_diff_code, code_after_change
            )
            if quote_problem is not None:
                problems[req_id] = quote_problem
        seen_ids.add(req_id)

    for requirement in requirements:
        if requirement.req_id not in seen_ids:
            problems[requirement.req_id] = "no status from the model"
    return problems
