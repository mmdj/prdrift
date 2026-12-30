"""The table of cases comes from the committed files of the eval runs."""

import logging
from pathlib import Path
from typing import get_args

import pytest

from demo.case_table import KIND_TITLES, LEVEL_TITLES, MARK_LOOKS, make_case_table
from demo.eval_cases import (
    CASES_FOLDER,
    CaseAnswer,
    ComparedCase,
    Mark,
    describe_problems,
    load_compared_cases,
    parse_case_table,
)
from demo.eval_numbers import EvalNumbers, load_newest_numbers
from evals.case_format import CaseKind, Level

RUN_NAME = "20261201T000000Z_a"
HOSTILE_TEXT = "<img src=x onerror=alert(1)>"

CSV_TEXT = """\
run_name,case_id,level,outcome,is_right
a,case1,drift,answered,True
a,case2,drift,answered,False
a,case3,drift,invalid_answer,False
a,case4,drift,error,False
"""
REPORT = """\
# Eval report: anthropic, a

## Cases

| Case | Group | Kind | What went wrong | Cost |
|---|---|---|---|---|
| case1 | synthetic | negative_control | - | 1 + 2 tokens, n/a, 1.0 s |
| case2 | synthetic | flip_rule | REQ-002 DONE, expected CONTRADICTED | 1 + 2 tokens, n/a, 1.0 s |
| case3 | synthetic | flip_rule | unusable answer: LLMResponseError | 1 + 2 tokens, n/a, 1.0 s |
| case4 | synthetic | flip_rule | not run: LLMTimeoutError | no calls |
"""


@pytest.fixture
def numbers() -> EvalNumbers:
    """Return the numbers of a committed run under the name of the test run."""
    first_numbers = next(iter(load_newest_numbers().values()))
    return first_numbers.model_copy(update={"model": "a", "run_name": RUN_NAME})


def write_run(
    folder: Path, csv_text: str = CSV_TEXT, report: str = REPORT, run_name: str = RUN_NAME
) -> None:
    """Write both files of a run."""
    (folder / f"{run_name}.csv").write_text(csv_text, encoding="utf-8")
    (folder / f"{run_name}.md").write_text(report, encoding="utf-8")


def test_every_newest_run_can_be_read():
    models = list(load_newest_numbers().values())

    cases = load_compared_cases(models)

    assert len(cases) == 21
    for case in cases:
        assert case.note
        assert case.answers.keys() == {numbers.model for numbers in models}
        for answer in case.answers.values():
            assert "another mistake, see the report" not in answer.problems


def test_mark_and_problem_come_from_the_two_files(tmp_path: Path, numbers: EvalNumbers):
    write_run(tmp_path)

    cases = load_compared_cases([numbers], tmp_path, tmp_path)

    assert [case.answers["a"] for case in cases] == [
        CaseAnswer(mark="right"),
        CaseAnswer(mark="wrong", problems=("REQ-002: said DONE, right is CONTRADICTED",)),
        CaseAnswer(mark="no answer", problems=("gave no usable answer",)),
        CaseAnswer(mark="not run", problems=("the case could not be run",)),
    ]
    assert [case.kind for case in cases[:2]] == ["negative_control", "flip_rule"]


@pytest.mark.parametrize(
    ("csv_text", "report"),
    [
        ("half a fi", REPORT),
        ("", REPORT),
        (CSV_TEXT + '"' + "x" * 200_000, REPORT),
        (CSV_TEXT.replace("answered,True", "answered,perhaps"), REPORT),
        (CSV_TEXT.replace("a,case4,drift,error,False\n", ""), REPORT),
        (CSV_TEXT + "a,case1,drift,answered,True\n", REPORT),
        (CSV_TEXT.replace("case1,drift,answered,True", "case1,drift,answered,False"), REPORT),
        (CSV_TEXT, "half a report"),
        (CSV_TEXT, REPORT.replace("| no calls |\n", "")),
        (CSV_TEXT, REPORT.replace("negative_control", "new_kind")),
    ],
    ids=[
        "CSV without columns",
        "empty CSV",
        "endless CSV field",
        "unknown value",
        "cut CSV",
        "repeated case",
        "files disagree",
        "report without a table",
        "cut report",
        "unknown kind",
    ],
)
def test_broken_file_hides_only_its_model(
    csv_text: str,
    report: str,
    tmp_path: Path,
    numbers: EvalNumbers,
    caplog: pytest.LogCaptureFixture,
):
    write_run(tmp_path)
    write_run(tmp_path, csv_text, report, run_name="broken")
    broken = numbers.model_copy(update={"model": "b", "run_name": "broken"})

    with caplog.at_level(logging.WARNING):
        cases = load_compared_cases([broken, numbers], tmp_path, CASES_FOLDER)

    assert len(cases) == 4
    assert all(case.answers.keys() == {"a"} for case in cases)
    assert "the cases of eval run broken are not shown" in caplog.text


@pytest.mark.parametrize("extension", ["csv", "md"])
def test_missing_file_hides_only_its_model(extension: str, tmp_path: Path, numbers: EvalNumbers):
    write_run(tmp_path)
    write_run(tmp_path, run_name="broken")
    (tmp_path / f"broken.{extension}").unlink()
    broken = numbers.model_copy(update={"model": "b", "run_name": "broken"})

    cases = load_compared_cases([broken, numbers], tmp_path, CASES_FOLDER)

    assert all(case.answers.keys() == {"a"} for case in cases)


def test_case_without_a_readable_label_keeps_its_answers(tmp_path: Path, numbers: EvalNumbers):
    write_run(tmp_path)

    cases = load_compared_cases([numbers], tmp_path, tmp_path / "no cases")

    assert [case.note for case in cases] == ["", "", "", ""]
    assert "case1" in make_case_table(cases, ["a"])


def test_problems_are_told_without_the_words_of_the_model():
    problems = describe_problems(
        "REQ-001 MISSING, expected DONE or NEEDS_DECISION; "
        f'reported as undocumented "{HOSTILE_TEXT}; and more"'
    )

    assert problems == (
        "REQ-001: said MISSING, right is DONE or NEEDS_DECISION",
        "reported extra behaviour that is not there",
    )


def test_equal_problems_are_counted():
    assert describe_problems('extra "One"; extra "Two"') == (
        "took a sentence that is not a requirement (x2)",
    )


def test_unknown_problem_is_named_and_not_quoted():
    assert describe_problems(HOSTILE_TEXT) == ("another mistake, see the report",)


def test_escaped_border_inside_a_quote_does_not_split_the_cell():
    report = REPORT.replace(
        "REQ-002 DONE, expected CONTRADICTED", 'reported as undocumented "a \\| b"'
    )

    assert parse_case_table(report)["case2"].problems == 'reported as undocumented "a \\| b"'


def make_case(**changes: object) -> ComparedCase:
    """Return a case that model "a" got wrong."""
    case = ComparedCase(
        case_id="case1",
        level="drift",
        kind="flip_rule",
        note="A note.",
        requirement_texts=("Tea is free.", "Coffee costs 5."),
        answers={"a": CaseAnswer(mark="wrong", problems=("REQ-002: said DONE, right is MISSING",))},
    )
    return case.model_copy(update=changes)


def test_row_tells_the_mistake_and_only_the_requirement_it_is_about():
    table = make_case_table([make_case()], ["a"])

    assert "<b>REQ-002</b> Coffee costs 5." in table
    assert "Tea is free." not in table
    assert "said DONE, right is MISSING" in table


def test_row_is_named_by_its_kind_or_by_the_note_of_a_case_written_by_hand():
    made_row = make_case_table([make_case()], ["a"])
    hand_row = make_case_table([make_case(kind="hand_labelled")], ["a"])

    assert "<b>A rule is changed</b><small>A note.</small>" in made_row
    assert "<b>A note.</b><small>Written by hand</small>" in hand_row


def test_case_that_could_not_be_run_is_not_counted():
    answers = {"a": CaseAnswer(mark="not run", problems=("the case could not be run",))}

    table = make_case_table([make_case(), make_case(answers=answers)], ["a"])

    assert "0 of 1 right" in table


def test_row_without_mistakes_says_so():
    table = make_case_table([make_case(answers={"a": CaseAnswer(mark="right")})], ["a"])

    assert "No model made a mistake here." in table
    assert "1 of 1 right" in table


def test_model_whose_run_lacks_the_case_is_marked_and_not_counted():
    table = make_case_table([make_case()], ["a", "b"])

    assert "not run</b>" in table
    assert "0 of 0 right" in table


def test_texts_of_the_case_are_escaped():
    case = make_case(note=HOSTILE_TEXT, requirement_texts=("Tea.", HOSTILE_TEXT))

    assert "<img" not in make_case_table([case], [HOSTILE_TEXT, "a"])


def test_every_kind_level_and_mark_has_its_words():
    assert KIND_TITLES.keys() == set(get_args(CaseKind))
    assert LEVEL_TITLES.keys() == set(get_args(Level))
    assert MARK_LOOKS.keys() == set(get_args(Mark))
