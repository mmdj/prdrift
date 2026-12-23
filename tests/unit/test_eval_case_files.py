"""The cases committed in evals/cases: each still equals the place its labels come from."""

from collections import Counter

import pytest

from evals.base_pair import load_base_pair
from evals.case_format import EvalCase, load_cases
from evals.generator import BASES_FOLDER, CASES_FOLDER, generate_case
from experiments import baseline
from prdrift.domain.models import ExtractedRequirement

EVAL_CASES = load_cases(CASES_FOLDER)
GENERATED_CASES = [case for case in EVAL_CASES if case.expected.kind != "hand_labelled"]
HAND_LABELLED_CASES = [case for case in EVAL_CASES if case.expected.kind == "hand_labelled"]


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
            "hand_labelled",
        },
        "extraction": {"plant_requirement", "add_non_requirement"},
    }
    assert group_counts["hebrew"] >= 1
    assert group_counts["vague_prd"] >= 1


@pytest.mark.parametrize("eval_case", GENERATED_CASES, ids=lambda case: case.case_id)
def test_a_generated_case_is_what_the_generator_makes_today(eval_case: EvalCase):
    # A changed base pair or mutation must not leave an old case with old labels behind.
    base_name, kind, seed = eval_case.case_id.rsplit("-", maxsplit=2)
    assert kind == eval_case.expected.kind

    pair = load_base_pair(BASES_FOLDER / base_name)

    assert generate_case(pair, eval_case.expected.kind, int(seed)) == eval_case


def test_every_old_case_is_converted_under_its_old_name():
    assert {eval_case.case_id for eval_case in HAND_LABELLED_CASES} == set(baseline.EXPECTED)
    assert len(HAND_LABELLED_CASES) == 9


@pytest.mark.parametrize("eval_case", HAND_LABELLED_CASES, ids=lambda case: case.case_id)
def test_a_converted_case_expects_what_the_old_table_says(eval_case: EvalCase):
    expected = eval_case.expected
    answers: dict[str, str | bool] = {}
    for number, requirement in enumerate(expected.requirements, start=1):
        # The old table has one right status per requirement.
        (answers[f"REQ-{number:03d}"],) = requirement.accepted_statuses
    answers["EXTRA"] = bool(expected.undocumented_behaviour)

    assert answers == baseline.EXPECTED[eval_case.case_id]


@pytest.mark.parametrize("eval_case", HAND_LABELLED_CASES, ids=lambda case: case.case_id)
def test_a_converted_case_has_the_old_texts_and_labels(eval_case: EvalCase):
    old_diff_path = baseline.CASES_DIR / f"{eval_case.case_id}.diff"
    old_requirements = baseline.load_approved_requirements()
    # Every field of the label, so an edited "critical" or "ambiguous" is noticed too.
    label_fields = set(ExtractedRequirement.model_fields)

    assert eval_case.expected.ignored_paths == baseline.CASE_IGNORED_PATHS.get(
        eval_case.case_id, ()
    )
    assert eval_case.diff == old_diff_path.read_text(encoding="utf-8")
    assert eval_case.prd_text == (baseline.CASES_DIR / "criteria.md").read_text(encoding="utf-8")
    assert [
        requirement.model_dump(include=label_fields)
        for requirement in eval_case.expected.requirements
    ] == [requirement.model_dump(include=label_fields) for requirement in old_requirements]
