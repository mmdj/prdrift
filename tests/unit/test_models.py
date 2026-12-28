import pytest
from pydantic import ValidationError

from prdrift.domain.models import CheckResult, ExtractionResult, Requirement, RequirementStatus

# Any sha256 hex digest will do: these tests check the model, not how the key is made.
QUOTE_KEY = "a" * 64


def test_valid_requirement_is_created():
    requirement = Requirement(
        req_id="REQ-001",
        text="The cart holds at most 10 items.",
        quote="A cart can contain up to 10 items.",
        quote_key=QUOTE_KEY,
        category="limit",
    )
    assert requirement.req_id == "REQ-001"
    assert requirement.category == "limit"


def test_defaults():
    requirement = Requirement(
        req_id="REQ-002", text="x", quote="x", quote_key=QUOTE_KEY, category="ui"
    )
    assert requirement.critical is False
    assert requirement.ambiguous is False
    assert requirement.phase == 1
    assert requirement.anchor_id is None


@pytest.mark.parametrize(
    ("model_phase", "stored_phase"), [(-3, 1), (0, 1), ("0", 1), (1, 1), (2, 2)]
)
def test_a_phase_below_one_becomes_the_first_phase(model_phase, stored_phase):
    answer = {
        "requirements": [
            {"text": "x", "quote": "x", "category": "functional", "phase": model_phase},
        ]
    }

    [requirement] = ExtractionResult.model_validate(answer).requirements

    assert requirement.phase == stored_phase


def test_wrong_id_is_rejected():
    with pytest.raises(ValidationError):  # "this block MUST raise ValidationError"
        Requirement(req_id="R1", text="x", quote="x", quote_key=QUOTE_KEY, category="limit")


def test_wrong_category_is_rejected():
    with pytest.raises(ValidationError):
        Requirement(
            req_id="REQ-003",
            text="x",
            quote="x",
            quote_key=QUOTE_KEY,
            category="performance",  # type: ignore[arg-type]  # the wrong value is the test
        )


def test_requirement_without_a_quote_key_is_rejected():
    with pytest.raises(ValidationError):
        # The missing argument is the test.
        Requirement(req_id="REQ-004", text="x", quote="x", category="limit")  # type: ignore[call-arg]


def test_quote_key_that_is_not_a_sha256_hex_is_rejected():
    with pytest.raises(ValidationError):
        Requirement(req_id="REQ-005", text="x", quote="x", quote_key="abc", category="limit")


def test_schema_sent_to_the_model_has_no_fields_our_code_fills():
    schema = ExtractionResult.model_json_schema()

    requirement_fields = schema["$defs"]["ExtractedRequirement"]["properties"]
    assert "quote" in requirement_fields
    assert not {"req_id", "quote_key", "anchor_id"} & set(requirement_fields)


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
    # An ID in the answer (old prompts v1-v4 asked for one) is ignored, not trusted.
    assert not hasattr(result.requirements[0], "req_id")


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


@pytest.mark.parametrize("req_id", ["REQ-001", "REQ-999", "REQ-1000", "REQ-12345"])
def test_requirement_and_status_accept_three_or_more_digits(req_id):
    requirement = Requirement(
        req_id=req_id, text="x", quote="x", quote_key=QUOTE_KEY, category="limit"
    )
    status = RequirementStatus(req_id=req_id, status="DONE", reason="Done.")

    assert requirement.req_id == req_id
    assert status.req_id == req_id


# "\u0661\u0662\u0663" is 123 in Arabic-Indic digits: \d would accept it, the database refuses it.
@pytest.mark.parametrize(
    "req_id", ["REQ-01", "REQ-1", "req-001", "REQ-001 ", "REQ-\u0661\u0662\u0663"]
)
def test_requirement_and_status_refuse_other_ids(req_id):
    with pytest.raises(ValidationError, match="req_id"):
        Requirement(req_id=req_id, text="x", quote="x", quote_key=QUOTE_KEY, category="limit")
    with pytest.raises(ValidationError, match="req_id"):
        RequirementStatus(req_id=req_id, status="DONE", reason="Done.")
