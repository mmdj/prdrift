"""The section "Code checks the model" runs the real check of the product on ready answers."""

import pytest

from demo.quote_check import CLAIMED_PROOFS, ClaimedProof, check_claimed_proof
from prdrift.domain.diff import parse_unified_diff

PROOFS = {proof.title: proof for proof in CLAIMED_PROOFS}


@pytest.mark.parametrize(
    ("title", "reason"),
    [
        ("Changed", "DONE quote not found in the code after the change"),
        ("Deleted", "DONE quote not found in the code after the change"),
        ("None", "DONE without a diff_quote"),
    ],
)
def test_done_without_a_real_line_goes_to_a_person(title: str, reason: str):
    status = check_claimed_proof(PROOFS[title])

    assert status.status == "NEEDS_DECISION"
    assert reason in status.reason


def test_done_with_a_real_line_stays_done():
    assert check_claimed_proof(PROOFS["Real"]).status == "DONE"


def test_deleted_line_is_in_the_diff_only_as_deleted():
    proof = PROOFS["Deleted"]

    assert proof.quote is not None
    assert [line for line in proof.diff.splitlines() if proof.quote in line] == [
        f"-    {proof.quote}"
    ]


@pytest.mark.parametrize("proof", CLAIMED_PROOFS, ids=lambda proof: proof.title)
def test_code_of_every_answer_is_a_real_diff(proof: ClaimedProof):
    [changed_file] = parse_unified_diff(proof.diff)

    assert changed_file.path == "pricing.py"
