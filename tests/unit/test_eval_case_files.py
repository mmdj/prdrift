"""The cases committed in evals/cases: each still equals the place its labels come from."""

import re
from collections import Counter
from pathlib import Path

import pytest

from evals.base_pair import load_base_pair
from evals.case_format import EvalCase, load_cases
from evals.generator import BASES_FOLDER, CASES_FOLDER, generate_case
from prdrift.domain.models import ExtractedRequirement

EVAL_CASES = load_cases(CASES_FOLDER)
GENERATED_CASES = [case for case in EVAL_CASES if case.expected.kind != "hand_labelled"]
HAND_LABELLED_CASES = [case for case in EVAL_CASES if case.expected.kind == "hand_labelled"]

# The place the hand-labelled cases were converted from: the README shows these diffs, and
# expected.md keeps the reason behind each label.
OLD_CASES_FOLDER = Path(__file__).parents[2] / "cases"


def read_expected_table() -> dict[str, list[str | bool]]:
    """Read cases/expected.md: case -> its statuses, then whether there is extra behaviour."""
    answers_by_case: dict[str, list[str | bool]] = {}
    for line in (OLD_CASES_FOLDER / "expected.md").read_text(encoding="utf-8").splitlines():
        # "| case2 | DONE | **MISSING** (no cap) | DONE | no |"
        if line.startswith("| case"):
            case_id, *status_cells, extra_cell = [cell.strip() for cell in line.split("|")[1:-1]]
            statuses = [re.findall("[A-Z_]+", cell)[0] for cell in status_cells]
            answers_by_case[case_id] = [*statuses, extra_cell != "no"]
    return answers_by_case


EXPECTED_TABLE = read_expected_table()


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
    assert {eval_case.case_id for eval_case in HAND_LABELLED_CASES} == set(EXPECTED_TABLE)
    assert len(HAND_LABELLED_CASES) == 9


@pytest.mark.parametrize("eval_case", HAND_LABELLED_CASES, ids=lambda case: case.case_id)
def test_a_converted_case_expects_what_the_old_table_says(eval_case: EvalCase):
    answers: list[str | bool] = []
    for requirement in eval_case.expected.requirements:
        # The old table has one right status per requirement.
        (status,) = requirement.accepted_statuses
        answers.append(status)
    answers.append(bool(eval_case.expected.undocumented_behaviour))

    assert answers == EXPECTED_TABLE[eval_case.case_id]


@pytest.mark.parametrize("eval_case", HAND_LABELLED_CASES, ids=lambda case: case.case_id)
def test_a_converted_case_has_the_old_texts(eval_case: EvalCase):
    old_diff_path = OLD_CASES_FOLDER / f"{eval_case.case_id}.diff"
    ignored_paths = ("legacy/**",) if eval_case.case_id == "case9" else ()

    assert eval_case.expected.ignored_paths == ignored_paths
    assert eval_case.diff == old_diff_path.read_text(encoding="utf-8")
    assert eval_case.prd_text == (OLD_CASES_FOLDER / "criteria.md").read_text(encoding="utf-8")


def test_the_converted_cases_label_their_shared_requirements_the_same_way():
    # One PRD, nine PRs: an edited "critical" or "ambiguous" in one case only is a mistake.
    label_fields = set(ExtractedRequirement.model_fields)
    labels_by_case = [
        [
            requirement.model_dump(include=label_fields)
            for requirement in eval_case.expected.requirements
        ]
        for eval_case in HAND_LABELLED_CASES
    ]

    assert len(labels_by_case[0]) == 3
    assert all(labels == labels_by_case[0] for labels in labels_by_case)
