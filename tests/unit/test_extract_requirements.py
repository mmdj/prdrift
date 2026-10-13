import pytest
from pydantic import ValidationError

from prdrift.application.extract_requirements import extract_requirements
from tests.fakes import FakeLLMClient

PRD_TEXT = "Staff accounts never get the discount."


def test_answer_is_validated_into_requirements():
    answer_text = (
        '{"requirements": [{"req_id": "REQ-001", "text": "Staff get no discount.",'
        ' "quote": "Staff accounts never get the discount.", "category": "functional"}]}'
    )
    fake_client = FakeLLMClient(answer_text)

    requirements = extract_requirements(PRD_TEXT, fake_client)

    assert [requirement.req_id for requirement in requirements] == ["REQ-001"]
    assert PRD_TEXT in fake_client.prompts[0]


def test_answer_that_breaks_the_schema_raises():
    fake_client = FakeLLMClient('{"requirements": [{"req_id": "R1"}]}')

    with pytest.raises(ValidationError):
        extract_requirements(PRD_TEXT, fake_client)
