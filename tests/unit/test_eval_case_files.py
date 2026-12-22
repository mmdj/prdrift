"""The cases committed in evals/cases: every one loads and still follows from its base pair."""

from collections import Counter

import pytest

from evals.base_pair import load_base_pair
from evals.case_format import EvalCase, load_cases
from evals.generator import BASES_FOLDER, CASES_FOLDER, generate_case

EVAL_CASES = load_cases(CASES_FOLDER)


def test_both_levels_every_mutation_and_the_hard_groups_are_covered():
    kinds_by_level = {
        level: {case.expected.kind for case in EVAL_CASES if case.expected.level == level}
        for level in ("drift", "extraction")
    }
    group_counts = Counter(case.expected.group for case in EVAL_CASES)

    assert kinds_by_level == {
        "drift": {
            "negative_control",
            "drop_function",
            "flip_rule",
            "add_unrequested_behaviour",
            "touch_unrelated_file",
            "drop_some_parts",
        },
        "extraction": {"plant_requirement", "add_non_requirement"},
    }
    assert group_counts["hebrew"] >= 1
    assert group_counts["vague_prd"] >= 1


@pytest.mark.parametrize("eval_case", EVAL_CASES, ids=lambda case: case.case_id)
def test_a_committed_case_is_what_the_generator_makes_today(eval_case: EvalCase):
    # A changed base pair or mutation must not leave an old case with old labels behind.
    base_name, kind, seed = eval_case.case_id.rsplit("-", maxsplit=2)
    assert kind == eval_case.expected.kind

    pair = load_base_pair(BASES_FOLDER / base_name)

    assert generate_case(pair, eval_case.expected.kind, int(seed)) == eval_case
