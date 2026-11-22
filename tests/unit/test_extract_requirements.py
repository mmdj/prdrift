import pytest
from pydantic import ValidationError

from prdrift.application.accounting import JsonLinesLedger, read_ledger
from prdrift.application.extract_requirements import PROMPT_VERSION, extract_requirements
from prdrift.domain.requirements import make_quote_key
from tests.fakes import FakeLLMClient

PRD_TEXT = "Staff accounts never get the discount."


def test_answer_is_validated_into_requirements(tmp_path):
    answer_text = (
        '{"requirements": [{"text": "Staff get no discount.",'
        ' "quote": "Staff accounts never get the discount.", "category": "functional"}]}'
    )
    fake_client = FakeLLMClient(answer_text)

    ledger_path = tmp_path / "ledger.jsonl"

    requirements = extract_requirements(
        PRD_TEXT, fake_client, run_entries=[], ledger=JsonLinesLedger(ledger_path)
    )

    assert [requirement.req_id for requirement in requirements] == ["REQ-001"]
    assert requirements[0].quote_key == make_quote_key("Staff accounts never get the discount.")
    assert PRD_TEXT in fake_client.prompts[0]
    [entry] = read_ledger(ledger_path)
    assert (entry.prompt_name, entry.prompt_version) == ("extract_requirements", PROMPT_VERSION)
    assert entry.ok is True


def test_ids_from_the_model_are_replaced_by_our_own(tmp_path):
    # An old prompt (v1-v4) still makes the model number requirements, here in a wrong order.
    answer_text = (
        '{"requirements": ['
        '{"req_id": "REQ-007", "text": "Staff get no discount.",'
        ' "quote": "Staff accounts never get", "category": "functional"},'
        '{"req_id": "REQ-002", "text": "The discount exists.",'
        ' "quote": "the discount", "category": "functional"}]}'
    )

    requirements = extract_requirements(
        PRD_TEXT,
        FakeLLMClient(answer_text),
        prompt_version="v3",
        run_entries=[],
        ledger=JsonLinesLedger(tmp_path / "ledger.jsonl"),
    )

    assert [requirement.req_id for requirement in requirements] == ["REQ-001", "REQ-002"]


def test_default_prompt_does_not_ask_the_model_for_ids(tmp_path):
    fake_client = FakeLLMClient('{"requirements": []}')

    extract_requirements(
        PRD_TEXT, fake_client, run_entries=[], ledger=JsonLinesLedger(tmp_path / "ledger.jsonl")
    )

    assert "req_id" not in fake_client.prompts[0]
    assert "REQ-" not in fake_client.prompts[0]
    # Our IDs follow the answer order, so the prompt must ask for the document order.
    assert "in document order" in fake_client.prompts[0]


def test_answer_that_breaks_the_schema_raises(tmp_path):
    fake_client = FakeLLMClient('{"requirements": [{"req_id": "R1"}]}')

    with pytest.raises(ValidationError):
        extract_requirements(
            PRD_TEXT, fake_client, run_entries=[], ledger=JsonLinesLedger(tmp_path / "ledger.jsonl")
        )
