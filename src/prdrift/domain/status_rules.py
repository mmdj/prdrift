"""Who may set which status of a requirement (ADR-0024). Pure functions, no I/O.

NOT_IN_THIS_PR says that a requirement is not this PR's job. That is a planning decision, so only a
person sets it, for one PR. A model that answers NOT_IN_THIS_PR is guessing the PR's scope, and the
guess can hide a real gap: with retrieval, code that was not found looks to the model exactly like
code that was never written. So a model answer NOT_IN_THIS_PR becomes MISSING, and the reason
says why.

NOT_VERIFIED says that the check did not read every file that may hold the requirement. Only the
code knows which files it left out (domain/unread_files.py), so a model answer NOT_VERIFIED
becomes MISSING too; the unread-files rule may then turn it into NOT_VERIFIED with the files named.
"""

from prdrift.domain.models import CheckResult, RequirementStatus, Status

# The status that only a person sets.
PERSON_ONLY_STATUS: Status = "NOT_IN_THIS_PR"
# Starts the reason of a status changed by this rule. It starts like every other reason the check
# gate changes ("gate: "), so a reader sees that PRDrift, not the model, set it;
# apply_status_gate() logs how many there were, apart from the statuses the model could not prove.
MODEL_NOT_IN_THIS_PR_REASON_PREFIX = (
    "gate: the model answered NOT_IN_THIS_PR, which only a person (PM or lead) sets: "
)
# The status that only the code sets, from the files the noise filter left out.
CODE_ONLY_STATUS: Status = "NOT_VERIFIED"
MODEL_NOT_VERIFIED_REASON_PREFIX = (
    "gate: the model answered NOT_VERIFIED, which only PRDrift sets from the files it did not "
    "read: "
)


def replace_model_not_in_this_pr(check_result: CheckResult) -> CheckResult:
    """Return the result with every NOT_IN_THIS_PR from the model turned into MISSING.

    The model's own reason is kept after a prefix. diff_quote is dropped: MISSING says the code is
    absent, so there is nothing a quote could prove. Running it twice changes nothing.
    """
    return replace_status_with_missing(
        check_result, PERSON_ONLY_STATUS, MODEL_NOT_IN_THIS_PR_REASON_PREFIX
    )


def replace_model_not_verified(check_result: CheckResult) -> CheckResult:
    """Return the result with every NOT_VERIFIED from the model turned into MISSING.

    Run on the model's answer only, before the unread-files rule sets NOT_VERIFIED itself.
    """
    return replace_status_with_missing(
        check_result, CODE_ONLY_STATUS, MODEL_NOT_VERIFIED_REASON_PREFIX
    )


def replace_status_with_missing(
    check_result: CheckResult, status: Status, reason_prefix: str
) -> CheckResult:
    """Return the result with every given status turned into MISSING, its reason after a prefix."""
    statuses = []
    for requirement_status in check_result.statuses:
        if requirement_status.status == status:
            statuses.append(
                RequirementStatus(
                    req_id=requirement_status.req_id,
                    status="MISSING",
                    reason=reason_prefix + requirement_status.reason,
                )
            )
        else:
            statuses.append(requirement_status)
    return CheckResult(
        statuses=statuses, undocumented_behaviour=check_result.undocumented_behaviour
    )
