from prdrift.application.check_pr import format_requirements_for_prompt
from prdrift.domain.models import Requirement


def test_requirements_are_one_line_each_with_ambiguity_reason():
    clear_requirement = Requirement(
        req_id="REQ-001", text="Orders from 100 get 10% off.", quote="x", category="functional"
    )
    ambiguous_requirement = Requirement(
        req_id="REQ-002",
        text="The discount is never more than 50.",
        quote="x",
        category="limit",
        ambiguous=True,
        ambiguity_reason="50 money or 50 percent?",
    )
    prompt_text = format_requirements_for_prompt([clear_requirement, ambiguous_requirement])
    assert prompt_text == (
        "REQ-001: Orders from 100 get 10% off.\n"
        "REQ-002 (ambiguous: 50 money or 50 percent?): The discount is never more than 50."
    )
