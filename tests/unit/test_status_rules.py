from prdrift.domain.models import CheckResult, RequirementStatus
from prdrift.domain.status_rules import (
    MODEL_NOT_IN_THIS_PR_REASON_PREFIX,
    MODEL_NOT_VERIFIED_REASON_PREFIX,
    replace_model_not_in_this_pr,
    replace_model_not_verified,
)


def make_result(*statuses: RequirementStatus) -> CheckResult:
    return CheckResult(statuses=list(statuses), undocumented_behaviour=["logs the card number"])


def test_only_the_not_in_this_pr_status_becomes_missing():
    done = RequirementStatus(
        req_id="REQ-001", status="DONE", reason="rate is 10%", diff_quote="rate = 0.10"
    )
    not_in_pull_request = RequirementStatus(
        req_id="REQ-002",
        status="NOT_IN_THIS_PR",
        reason="the diff does not touch the cap",
        diff_quote="rate = 0.10",
    )

    result = replace_model_not_in_this_pr(make_result(done, not_in_pull_request))

    assert result.statuses == [
        done,
        RequirementStatus(
            req_id="REQ-002",
            status="MISSING",
            reason=MODEL_NOT_IN_THIS_PR_REASON_PREFIX + "the diff does not touch the cap",
            diff_quote=None,
        ),
    ]
    assert result.undocumented_behaviour == ["logs the card number"]


def test_running_the_rule_twice_changes_nothing_more():
    once = replace_model_not_in_this_pr(
        make_result(RequirementStatus(req_id="REQ-001", status="NOT_IN_THIS_PR", reason="other"))
    )

    assert replace_model_not_in_this_pr(once) == once


def test_a_result_without_not_in_this_pr_is_returned_unchanged():
    result = make_result(RequirementStatus(req_id="REQ-001", status="MISSING", reason="no cap"))

    assert replace_model_not_in_this_pr(result) == result


def test_a_model_not_verified_becomes_missing():
    # Only the code knows which files it did not read (ADR-0015).
    result = make_result(
        RequirementStatus(req_id="REQ-001", status="NOT_VERIFIED", reason="maybe elsewhere"),
        RequirementStatus(req_id="REQ-002", status="MISSING", reason="no cap"),
    )

    replaced = replace_model_not_verified(result)

    assert replaced.statuses == [
        RequirementStatus(
            req_id="REQ-001",
            status="MISSING",
            reason=MODEL_NOT_VERIFIED_REASON_PREFIX + "maybe elsewhere",
        ),
        RequirementStatus(req_id="REQ-002", status="MISSING", reason="no cap"),
    ]
    assert replace_model_not_verified(replaced) == replaced
