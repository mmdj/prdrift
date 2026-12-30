"""Ready answers of a model that says DONE, and the product's own check of their quotes.

We wrote the answers, so every visitor sees each kind of wrong proof. The check is the real one:
apply_status_gate() runs after every answer of a model. It needs no model and costs nothing.
"""

from pydantic import BaseModel, ConfigDict

from demo.saved_examples import AnswerStatus
from prdrift.application.check_pr import apply_status_gate
from prdrift.domain.models import (
    CheckResult,
    ExtractedRequirement,
    RequirementStatus,
)
from prdrift.domain.requirements import assign_requirement_ids

CHECKED_REQUIREMENT = "The discount is never more than 50."

DIFF_WITH_LIMIT = """\
diff --git a/pricing.py b/pricing.py
--- a/pricing.py
+++ b/pricing.py
@@ -1,2 +1,3 @@
 def order_discount(total):
-    return 0
+    discount = total * 0.10
+    return min(discount, 50)
"""
DIFF_WITHOUT_LIMIT = """\
diff --git a/pricing.py b/pricing.py
--- a/pricing.py
+++ b/pricing.py
@@ -1,3 +1,3 @@
 def order_discount(total):
     discount = total * 0.10
-    return min(discount, 50)
+    return discount
"""


class ClaimedProof(BaseModel):
    """One answer DONE: the line of code the model shows as its proof, and the code it is about."""

    model_config = ConfigDict(frozen=True)

    title: str
    diff: str
    # None: the model shows no line at all.
    quote: str | None
    # Why the product decides so, for a visitor; the product's own reason is written for a developer.
    explanation: str


CLAIMED_PROOFS = (
    ClaimedProof(
        title="Changed",
        diff=DIFF_WITHOUT_LIMIT,
        quote="discount = min(total * 0.10, 50)",
        explanation="The model joined two lines into one. The code has no such line.",
    ),
    ClaimedProof(
        title="Deleted",
        diff=DIFF_WITHOUT_LIMIT,
        quote="return min(discount, 50)",
        explanation="The pull request deletes this line, so it proves nothing.",
    ),
    ClaimedProof(
        title="None",
        diff=DIFF_WITHOUT_LIMIT,
        quote=None,
        explanation="The model shows no line, so nothing proves its answer.",
    ),
    ClaimedProof(
        title="Real",
        diff=DIFF_WITH_LIMIT,
        quote="return min(discount, 50)",
        explanation="The line is in the new code, so the answer stays.",
    ),
)


def check_claimed_proof(proof: ClaimedProof) -> AnswerStatus:
    """Return the status the product shows after its check of the quote."""
    requirements = assign_requirement_ids(
        [
            ExtractedRequirement(
                text=CHECKED_REQUIREMENT, quote=CHECKED_REQUIREMENT, category="limit"
            )
        ]
    )
    answer = CheckResult(
        statuses=[
            RequirementStatus(
                req_id=requirements[0].req_id,
                status="DONE",
                reason="The discount is limited to 50.",
                diff_quote=proof.quote,
            )
        ],
        undocumented_behaviour=[],
    )
    [status] = apply_status_gate(requirements, answer, proof.diff).statuses
    return AnswerStatus.model_validate(status.model_dump())
