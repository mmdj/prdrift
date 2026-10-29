import pytest

from prdrift.domain.grounding import (
    find_status_problems,
    find_ungrounded_ids,
    is_quote_in_source,
    remove_deleted_lines,
    remove_diff_markers,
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
