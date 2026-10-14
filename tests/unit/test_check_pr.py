from prdrift.application.accounting import read_ledger
from prdrift.application.check_pr import check_pr, format_requirements_for_prompt
from prdrift.domain.models import Requirement
from tests.fakes import FakeLLMClient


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


def test_check_pr_validates_the_answer_and_sends_the_diff(tmp_path):
    answer_text = (
        '{"statuses": [{"req_id": "REQ-001", "status": "DONE", "reason": "rate is 10%"}],'
        ' "undocumented_behaviour": []}'
    )
    fake_client = FakeLLMClient(answer_text)
    requirement = Requirement(
        req_id="REQ-001", text="Orders from 100 get 10% off.", quote="x", category="functional"
    )

    ledger_path = tmp_path / "ledger.jsonl"

    check_result = check_pr(
        [requirement], "+    rate = 0.10", fake_client, run_id="pr-7", ledger_path=ledger_path
    )

    assert check_result.statuses[0].status == "DONE"
    assert fake_client.call_count == 1
    assert "+    rate = 0.10" in fake_client.prompts[0]
    [entry] = read_ledger(ledger_path)
    assert (entry.run_id, entry.prompt_name) == ("pr-7", "check_pr")
