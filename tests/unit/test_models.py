import pytest
from pydantic import ValidationError

from prdrift.domain.models import CheckResult, ExtractionResult, Requirement


def test_valid_requirement_is_created():
    requirement = Requirement(
        req_id="REQ-001",
        text="The cart holds at most 10 items.",
        quote="A cart can contain up to 10 items.",
        category="limit",
    )
    assert requirement.req_id == "REQ-001"
    assert requirement.category == "limit"


def test_defaults():
    requirement = Requirement(req_id="REQ-002", text="x", quote="x", category="ui")
    assert requirement.critical is False
    assert requirement.ambiguous is False
    assert requirement.phase == 1


def test_wrong_id_is_rejected():
    with pytest.raises(ValidationError):  # "this block MUST raise ValidationError"
        Requirement(req_id="R1", text="x", quote="x", category="limit")


def test_wrong_category_is_rejected():
    with pytest.raises(ValidationError):
        Requirement(req_id="REQ-003", text="x", quote="x", category="performance")


def test_extraction_result_parses_json():
    raw_json = """
    {
      "requirements": [
        {"req_id": "REQ-001", "text": "Discount is 10%.", "quote": "10% off",
         "category": "functional"},
        {"req_id": "REQ-002", "text": "Only admins can export.", "quote": "admins only",
         "category": "security", "critical": true}
      ]
    }
    """
    result = ExtractionResult.model_validate_json(raw_json)
    assert len(result.requirements) == 2
    assert result.requirements[1].critical is True


def test_check_result_parses_json():
    raw_json = """
    {
      "statuses": [
        {"req_id": "REQ-001", "status": "DONE", "reason": "Discount applied from 100.",
         "diff_quote": "if total >= 100:"},
        {"req_id": "REQ-002", "status": "MISSING", "reason": "No cap at 50.", "diff_quote": null}
      ],
      "undocumented_behaviour": []
    }
    """
    check_result = CheckResult.model_validate_json(raw_json)
    assert len(check_result.statuses) == 2
    assert check_result.statuses[1].status == "MISSING"
    assert check_result.statuses[1].diff_quote is None
    assert check_result.undocumented_behaviour == []


def test_unknown_status_is_rejected():
    raw_json = """
    {
      "statuses": [{"req_id": "REQ-001", "status": "PARTIAL", "reason": "x", "diff_quote": null}],
      "undocumented_behaviour": []
    }
    """
    with pytest.raises(ValidationError):
        CheckResult.model_validate_json(raw_json)
