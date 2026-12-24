import pytest

from prdrift.domain.grounding import (
    find_status_problems,
    find_ungrounded_ids,
    is_code_quote_in_diff,
    is_quote_in_source,
    remove_deleted_lines,
    remove_diff_markers,
    separate_ungrounded,
    split_diff_into_files,
)
from prdrift.domain.models import CheckResult, RequirementStatus
from tests.fakes import make_requirement

PRD_EXCERPT = """## Requirements
- Orders with a total of 100 or more get a 10% discount.
- The discount is never
  more than 50.
"""


def test_exact_quote_is_found():
    quote = "Orders with a total of 100 or more get a 10% discount."
    assert is_quote_in_source(quote, PRD_EXCERPT)


def test_quote_with_other_whitespace_is_found():
    # The excerpt breaks the line after "never"; the quote has a double space there.
    assert is_quote_in_source("The discount is never  more than 50.", PRD_EXCERPT)


def test_quote_with_other_letter_case_is_found():
    # The model lowered the first letter of a sentence it quoted.
    assert is_quote_in_source("the discount is never more than 50.", PRD_EXCERPT)


def test_quote_without_the_bold_marks_of_the_source_is_found():
    # The PRD makes "50" bold in Markdown; the model quotes the words without the stars.
    source = "- The discount is never more than **50**."
    assert is_quote_in_source("The discount is never more than 50.", source)


def test_quote_with_plain_quotes_is_found_in_typographic_source():
    source = (
        "Orders marked \N{LEFT DOUBLE QUOTATION MARK}gift\N{RIGHT DOUBLE QUOTATION MARK} ship free."
    )
    assert is_quote_in_source('Orders marked "gift" ship free.', source)


@pytest.mark.parametrize(
    "hyphen", ["\N{HYPHEN}", "\N{NON-BREAKING HYPHEN}", "\N{HEBREW PUNCTUATION MAQAF}"]
)
def test_quote_with_another_kind_of_hyphen_is_found(hyphen):
    # Seen in an eval run: the model copied a Hebrew sentence with a non-breaking hyphen before SMS.
    source = "- \u05ea\u05d6\u05db\u05d5\u05e8\u05ea \u05d1-SMS."
    assert is_quote_in_source(f"\u05ea\u05d6\u05db\u05d5\u05e8\u05ea \u05d1{hyphen}SMS.", source)


def test_changed_word_ending_is_not_found():
    # "Order" instead of "Orders": the model rewrote the text, not just the case.
    assert not is_quote_in_source("Order with a total of 100 or more", PRD_EXCERPT)


def test_paraphrase_is_not_found():
    assert not is_quote_in_source("Orders above 100 get 10% off.", PRD_EXCERPT)


def test_empty_quote_is_not_found():
    # "" in "any text" is True in Python; the check must not accept it.
    assert not is_quote_in_source("  \n ", PRD_EXCERPT)


def test_find_ungrounded_ids_returns_only_the_invented_quote():
    grounded_requirement = make_requirement(
        req_id="REQ-001",
        text="10% discount from 100.",
        quote="a total of 100 or more get a 10% discount",
        category="functional",
    )
    invented_requirement = make_requirement(
        req_id="REQ-002",
        text="Discount is capped.",
        quote="The discount is capped at 50.",  # not in the excerpt
        category="limit",
    )
    requirements = [grounded_requirement, invented_requirement]
    assert find_ungrounded_ids(requirements, PRD_EXCERPT) == ["REQ-002"]


DIFF = """diff --git a/shop/discount.py b/shop/discount.py
@@ -1,3 +1,4 @@
 def discount(total):
-    rate = 0.05
+    if total >= 100:
+        rate = 0.10
"""


def make_check_result(*statuses: RequirementStatus) -> CheckResult:
    return CheckResult(statuses=list(statuses), undocumented_behaviour=[])


def test_remove_diff_markers_strips_plus_minus_and_space():
    assert remove_diff_markers("+a\n-b\n c\n@@ d") == "a\nb\nc\n@@ d"


def test_grounded_statuses_have_no_problems():
    check_result = make_check_result(
        # The quote spans two diff lines; it is found only after the "+" markers are removed.
        RequirementStatus(
            req_id="REQ-001",
            status="DONE",
            reason="ok",
            diff_quote="if total >= 100:\n        rate = 0.10",
        ),
        RequirementStatus(req_id="REQ-002", status="MISSING", reason="no cap"),
    )
    requirements = [make_requirement("REQ-001"), make_requirement("REQ-002")]
    assert find_status_problems(requirements, check_result, DIFF) == {}


def test_requirement_without_status_is_a_problem():
    check_result = make_check_result(
        RequirementStatus(req_id="REQ-001", status="NOT_IN_THIS_PR", reason="not touched")
    )
    requirements = [make_requirement("REQ-001"), make_requirement("REQ-002")]
    assert find_status_problems(requirements, check_result, DIFF) == {
        "REQ-002": "no status from the model"
    }


def test_duplicate_status_is_a_problem():
    status = RequirementStatus(req_id="REQ-001", status="MISSING", reason="no cap")
    check_result = make_check_result(status, status)
    assert find_status_problems([make_requirement("REQ-001")], check_result, DIFF) == {
        "REQ-001": "more than one status for this requirement"
    }


def test_status_for_unknown_requirement_is_a_problem():
    check_result = make_check_result(
        RequirementStatus(req_id="REQ-001", status="MISSING", reason="no cap"),
        RequirementStatus(req_id="REQ-009", status="MISSING", reason="invented"),
    )
    assert find_status_problems([make_requirement("REQ-001")], check_result, DIFF) == {
        "REQ-009": "status for a requirement that does not exist"
    }


@pytest.mark.parametrize("status", ["DONE", "CONTRADICTED"])
def test_status_about_code_without_quote_is_a_problem(status):
    check_result = make_check_result(
        RequirementStatus(req_id="REQ-001", status=status, reason="no proof given")
    )
    assert find_status_problems([make_requirement("REQ-001")], check_result, DIFF) == {
        "REQ-001": f"{status} without a diff_quote"
    }


def test_contradicted_with_invented_quote_is_a_problem():
    check_result = make_check_result(
        RequirementStatus(
            req_id="REQ-001", status="CONTRADICTED", reason="wrong rate", diff_quote="rate = 0.15"
        )
    )
    assert find_status_problems([make_requirement("REQ-001")], check_result, DIFF) == {
        "REQ-001": "CONTRADICTED quote not found in the diff"
    }


def test_remove_deleted_lines_keeps_added_and_unchanged_lines():
    assert remove_deleted_lines("--- a/f.py\n-old\n+new\n same") == "+new\n same"


def test_done_quoting_a_deleted_line_is_a_problem():
    # "rate = 0.05" is only in a "-" line: that code is gone after the PR.
    diff = " def discount(total):\n-    rate = 0.05\n+    rate = 0.10\n"
    check_result = make_check_result(
        RequirementStatus(req_id="REQ-001", status="DONE", reason="ok", diff_quote="rate = 0.05")
    )
    assert find_status_problems([make_requirement("REQ-001")], check_result, diff) == {
        "REQ-001": "DONE quote not found in the code after the change"
    }


def test_contradicted_may_quote_a_deleted_line():
    # Deleting the cap is the contradiction, so the deleted line is the right proof.
    diff = "-    discount = min(discount, 50)\n+    discount = discount\n"
    check_result = make_check_result(
        RequirementStatus(
            req_id="REQ-001",
            status="CONTRADICTED",
            reason="cap removed",
            diff_quote="discount = min(discount, 50)",
        )
    )
    assert find_status_problems([make_requirement("REQ-001")], check_result, diff) == {}


WEBHOOK_DIFF = """diff --git a/api/webhooks.py b/api/webhooks.py
+def read_body(request, limit):
+    \"\"\"Return the body, or None when it grows over the limit.\"\"\"
+    # Read in parts, not all at once.
+    body = bytearray()
+    if not verify(secret, body, header):
+        logger.warning("rejected a delivery")
+        return JSONResponse(status_code=401)
diff --git a/api/health.py b/api/health.py
+def health():
+    return {"status": "ok"}
"""


def test_split_diff_into_files_cuts_at_every_file_header():
    files = split_diff_into_files(WEBHOOK_DIFF)
    assert len(files) == 2
    assert files[1].startswith("diff --git a/api/health.py")


def test_split_diff_without_header_is_one_part():
    assert split_diff_into_files("+a\n+b") == ["+a\n+b"]


def test_quote_that_skips_a_log_line_is_found():
    quote = "if not verify(secret, body, header):\n    return JSONResponse(status_code=401)"
    assert is_code_quote_in_diff(quote, remove_diff_markers(WEBHOOK_DIFF))


def test_quote_that_skips_docstring_and_comment_is_found():
    quote = "def read_body(request, limit):\n    body = bytearray()"
    assert is_code_quote_in_diff(quote, remove_diff_markers(WEBHOOK_DIFF))


@pytest.mark.parametrize("ellipsis", ["...", "\u2026", "    ...  "])
def test_quote_with_an_ellipsis_line_is_found(ellipsis):
    quote = f"def read_body(request, limit):\n{ellipsis}\n    return JSONResponse(status_code=401)"
    assert is_code_quote_in_diff(quote, remove_diff_markers(WEBHOOK_DIFF))


def test_quote_lines_in_the_wrong_order_are_not_found():
    quote = "body = bytearray()\ndef read_body(request, limit):"
    assert not is_code_quote_in_diff(quote, remove_diff_markers(WEBHOOK_DIFF))


def test_quote_lines_from_two_files_are_not_found():
    quote = 'body = bytearray()\nreturn {"status": "ok"}'
    assert not is_code_quote_in_diff(quote, remove_diff_markers(WEBHOOK_DIFF))


def test_quote_with_one_invented_line_is_not_found():
    quote = "body = bytearray()\nif len(body) > limit:\n    return JSONResponse(status_code=401)"
    assert not is_code_quote_in_diff(quote, remove_diff_markers(WEBHOOK_DIFF))


def test_ellipsis_inside_a_line_is_not_found():
    quote = "def read_body(request, limit):\n    return JSONResponse(...)"
    assert not is_code_quote_in_diff(quote, remove_diff_markers(WEBHOOK_DIFF))


@pytest.mark.parametrize("quote", ["...", "...\n\n...", "", "body = bytearray(1)\n..."])
def test_quote_without_a_real_code_line_is_not_found(quote):
    assert not is_code_quote_in_diff(quote, remove_diff_markers(WEBHOOK_DIFF))


@pytest.mark.parametrize("quote", ["...", "\u2026", " ...\n\u2026\n"])
@pytest.mark.parametrize("status", ["DONE", "CONTRADICTED"])
def test_a_quote_of_only_ellipsis_proves_nothing_although_the_code_has_one(status, quote):
    requirements = [make_requirement("REQ-001")]
    diff = 'diff --git a/a.py b/a.py\n@@ -1 +1 @@\n+print("wait...")\n'
    result = make_check_result(
        RequirementStatus(req_id="REQ-001", status=status, reason="", diff_quote=quote)
    )

    assert "REQ-001" in find_status_problems(requirements, result, diff)


def test_one_quote_line_cannot_match_one_code_line_twice():
    # Two quote lines need two code lines, even when both lines fit the same code line.
    quote = "body = bytearray()\nbody = bytearray()"
    assert not is_code_quote_in_diff(quote, remove_diff_markers(WEBHOOK_DIFF))


def test_done_quote_skipping_a_deleted_line_is_found_in_code_after_change():
    diff = "+    if total >= 100:\n-        rate = 0.05\n+        rate = 0.10\n+    return rate\n"
    check_result = make_check_result(
        RequirementStatus(
            req_id="REQ-001",
            status="DONE",
            reason="ok",
            diff_quote="if total >= 100:\n...\n    return rate",
        )
    )
    assert find_status_problems([make_requirement("REQ-001")], check_result, diff) == {}


def test_done_quote_with_a_deleted_line_in_the_middle_is_a_problem():
    diff = "+    if total >= 100:\n-        rate = 0.05\n+        rate = 0.10\n+    return rate\n"
    check_result = make_check_result(
        RequirementStatus(
            req_id="REQ-001",
            status="DONE",
            reason="ok",
            diff_quote="if total >= 100:\n    rate = 0.05\n    return rate",
        )
    )
    assert find_status_problems([make_requirement("REQ-001")], check_result, diff) == {
        "REQ-001": "DONE quote not found in the code after the change"
    }


def test_hebrew_comment_skipped_in_a_quote_is_found():
    diff = "+x = 1\n+# \u05d4\u05e2\u05e8\u05d4\n+y = 2\n"
    assert is_code_quote_in_diff("x = 1\ny = 2", remove_diff_markers(diff))


@pytest.mark.parametrize(
    "quote", ["def read_body(request, limit):\n    ...", "...\n    body = bytearray()"]
)
def test_one_real_line_with_an_ellipsis_line_is_found(quote):
    # The same line alone passes, so "..." around it must not turn it into a failure.
    assert is_code_quote_in_diff(quote, remove_diff_markers(WEBHOOK_DIFF))


def test_contradicted_quote_may_skip_lines_and_keep_a_deleted_one():
    # CONTRADICTED is checked against the whole diff: the deleted cap line is part of the proof.
    diff = (
        "+def apply(total, discount):\n"
        "-    discount = min(discount, 50)\n"
        "+    logger.info('discount %s', discount)\n"
        "+    return total - discount\n"
    )
    check_result = make_check_result(
        RequirementStatus(
            req_id="REQ-001",
            status="CONTRADICTED",
            reason="cap removed",
            diff_quote="def apply(total, discount):\n    discount = min(discount, 50)\n"
            "    return total - discount",
        )
    )
    assert find_status_problems([make_requirement("REQ-001")], check_result, diff) == {}


def test_contradicted_quote_with_lines_in_the_wrong_order_is_a_problem():
    diff = "+def apply(total, discount):\n-    discount = min(discount, 50)\n+    return total\n"
    check_result = make_check_result(
        RequirementStatus(
            req_id="REQ-001",
            status="CONTRADICTED",
            reason="cap removed",
            diff_quote="    return total\ndef apply(total, discount):",
        )
    )
    assert find_status_problems([make_requirement("REQ-001")], check_result, diff) == {
        "REQ-001": "CONTRADICTED quote not found in the diff"
    }


# Characters that end a line for str.splitlines(), but not for git: only "\n" does.
NOT_LINE_ENDS = ["\f", "\v", "\N{NEXT LINE}", "\N{LINE SEPARATOR}", "\r"]


@pytest.mark.parametrize("separator", NOT_LINE_ENDS)
@pytest.mark.parametrize("line_end", ["\n", "\r\n"])
def test_done_quoting_the_tail_of_a_deleted_line_is_a_problem(separator, line_end):
    deleted_line = f"-# old section{separator}discount = min(discount, 50)"
    diff = line_end.join(["@@ -1,2 +1 @@", deleted_line, " x = 1", ""])
    check_result = make_check_result(
        RequirementStatus(
            req_id="REQ-001",
            status="DONE",
            reason="capped",
            diff_quote="discount = min(discount, 50)",
        )
    )
    assert find_status_problems([make_requirement("REQ-001")], check_result, diff) == {
        "REQ-001": "DONE quote not found in the code after the change"
    }


@pytest.mark.parametrize("separator", NOT_LINE_ENDS)
def test_done_quoting_an_added_line_with_a_rare_separator_is_found(separator):
    diff = f"+# new section{separator}cap = 50\n+log(cap)\n+return min(discount, cap)\n"
    check_result = make_check_result(
        RequirementStatus(
            req_id="REQ-001",
            status="DONE",
            reason="capped",
            # The log line is left out, so the quote is compared line by line.
            diff_quote=f"# new section{separator}cap = 50\nreturn min(discount, cap)",
        )
    )
    assert find_status_problems([make_requirement("REQ-001")], check_result, diff) == {}


def test_separate_ungrounded_keeps_the_order_and_loses_nothing():
    first = make_requirement("REQ-001", quote="Orders get 10% off.")
    invented = make_requirement("REQ-002", quote="Refunds are paid within 3 days.")
    without_a_quote = make_requirement("REQ-003", quote=" ")
    last = make_requirement("REQ-004", quote="The discount is capped at 50.")

    grounded, ungrounded = separate_ungrounded(
        [first, invented, without_a_quote, last],
        "Orders get 10% off. The discount is capped at 50.",
    )

    assert grounded == [first, last]
    assert ungrounded == [invented, without_a_quote]


def test_separate_ungrounded_of_nothing_is_nothing():
    assert separate_ungrounded([], "Orders get 10% off.") == ([], [])
