"""Read who failed in which eval case from the committed files of a run in evals/reports/.

The CSV of a run says if the answer is right, its Markdown report says what went wrong. A problem in
the report may quote a model, so the page never gets that text: each problem is told in our words.
"""

import csv
import logging
import re
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from demo.eval_numbers import REPORTS_FOLDER, EvalNumbers
from evals.case_format import EXPECTED_FILE_NAME, CaseKind, ExpectedAnswer, Level, read_yaml_model
from evals.case_result import Outcome

logger = logging.getLogger(__name__)

CASES_FOLDER = Path(__file__).parents[1] / "evals" / "cases"

Mark = Literal["right", "wrong", "no answer", "not run"]

CASES_HEADER = "| Case | Group | Kind | What went wrong | Cost |"
# A "|" inside a cell is written as "\|".
CELL_BORDER = re.compile(r"(?<!\\)\|")
# In the report "-" stands for "nothing went wrong".
NO_PROBLEMS = "-"

WRONG_STATUS_PATTERN = re.compile(
    r"(?P<requirement>REQ-\d+) (?P<status>[A-Z_]+), expected (?P<expected>[A-Z_]+(?: or [A-Z_]+)*)"
)
# How evals/report.py starts the other problems, and the same in the words of the page.
PROBLEM_WORDS = {
    'missed "': "missed a requirement",
    'extra "': "took a sentence that is not a requirement",
    'not flagged as ambiguous "': "did not notice an unclear requirement",
    'wrongly flagged as ambiguous "': "called a clear requirement unclear",
    "undocumented behaviour not reported": "did not notice the extra behaviour",
    'reported as undocumented "': "reported extra behaviour that is not there",
    "unusable answer": "gave no usable answer",
    "not run": "the case could not be run",
}
# "; " also stands inside quotes, so a problem ends only where the next one starts.
PROBLEM_BORDER = re.compile(
    "; (?=REQ-\\d+ |" + "|".join(re.escape(start) for start in PROBLEM_WORDS) + ")"
)


class CaseAnswer(BaseModel):
    """How one model did in one case."""

    model_config = ConfigDict(frozen=True)

    mark: Mark
    # In our words; empty when nothing went wrong.
    problems: tuple[str, ...] = ()


class ComparedCase(BaseModel):
    """One case and the answer of every model that has it, by model name."""

    model_config = ConfigDict(frozen=True)

    case_id: str
    level: Level
    kind: CaseKind
    # What is special in the case and the texts of REQ-001, REQ-002 and so on; both are empty when
    # the label of the case cannot be read.
    note: str
    requirement_texts: tuple[str, ...]
    answers: dict[str, CaseAnswer]


class ReportedCase(BaseModel):
    """One row of the "Cases" table of a report."""

    model_config = ConfigDict(frozen=True)

    kind: CaseKind
    problems: str


class ScoredCase(BaseModel):
    """The columns of the CSV that the page needs."""

    model_config = ConfigDict(frozen=True)

    case_id: str
    level: Level
    outcome: Outcome
    is_right: bool


class RunCase(BaseModel):
    """One case of one run, put together from both files."""

    model_config = ConfigDict(frozen=True)

    case_id: str
    level: Level
    kind: CaseKind
    answer: CaseAnswer


def parse_case_table(report: str) -> dict[str, ReportedCase]:
    """Return the rows of the "Cases" table by case id; raise ValueError when it is broken."""
    _, header, table = report.partition(CASES_HEADER)
    if not header:
        raise ValueError("the report has no table of cases")
    cases: dict[str, ReportedCase] = {}
    # The first line is the rest of the header, the second one the border under it.
    for line in table.splitlines()[2:]:
        cells = [cell.strip() for cell in CELL_BORDER.split(line)]
        if len(cells) != 7:
            raise ValueError("a row of the table of cases is broken")
        # A line starts and ends with "|", so the first and the last cell are empty.
        _, case_id, _, kind, problems, _, _ = cells
        cases[case_id] = ReportedCase.model_validate({"kind": kind, "problems": problems})
    return cases


def describe_problem(problem: str) -> str:
    """Return one problem of a report in our words, without any text of a model."""
    wrong_status = WRONG_STATUS_PATTERN.fullmatch(problem)
    if wrong_status is not None:
        return "{requirement}: said {status}, right is {expected}".format(
            **wrong_status.groupdict()
        )
    for start, words in PROBLEM_WORDS.items():
        if problem.startswith(start):
            return words
    return "another mistake, see the report"


def describe_problems(problems: str) -> tuple[str, ...]:
    """Return every problem of one case in our words; equal ones become one with a count."""
    if problems == NO_PROBLEMS:
        return ()
    counts = Counter(describe_problem(problem) for problem in PROBLEM_BORDER.split(problems))
    return tuple(words if count == 1 else f"{words} (x{count})" for words, count in counts.items())


def find_mark(case: ScoredCase) -> Mark:
    """Return the mark of the answer; an unusable answer is not the same as a wrong one."""
    if case.outcome == "invalid_answer":
        return "no answer"
    if case.outcome == "error":
        return "not run"
    return "right" if case.is_right else "wrong"


def load_run_cases(run_name: str, reports_folder: Path) -> list[RunCase]:
    """Return the cases of one run; raise ValueError, OSError or csv.Error when it is unusable."""
    with (reports_folder / f"{run_name}.csv").open(encoding="utf-8", newline="") as csv_file:
        scored_cases = [ScoredCase.model_validate(row) for row in csv.DictReader(csv_file)]
    report = (reports_folder / f"{run_name}.md").read_text(encoding="utf-8")
    reported_cases = parse_case_table(report)
    # A file that was cut off must not look like a run with fewer cases.
    if sorted(case.case_id for case in scored_cases) != sorted(reported_cases):
        raise ValueError("the CSV and the report have different cases")
    cases = []
    for scored in scored_cases:
        reported = reported_cases[scored.case_id]
        answer = CaseAnswer(mark=find_mark(scored), problems=describe_problems(reported.problems))
        if (answer.mark == "right") != (not answer.problems):
            raise ValueError(f"the CSV and the report disagree about {scored.case_id}")
        cases.append(
            RunCase(case_id=scored.case_id, level=scored.level, kind=reported.kind, answer=answer)
        )
    return cases


def make_compared_case(
    case: RunCase, answers: dict[str, CaseAnswer], cases_folder: Path
) -> ComparedCase:
    """Return the case with its label; a label that cannot be read hides only itself."""
    note = ""
    requirement_texts: tuple[str, ...] = ()
    try:
        label = read_yaml_model(cases_folder / case.case_id / EXPECTED_FILE_NAME, ExpectedAnswer)
        note = label.note
        # The evals number the requirements in the order of the label.
        requirement_texts = tuple(requirement.text for requirement in label.requirements)
    except (ValueError, OSError) as error:
        logger.warning("the label of eval case %s is not shown: %s", case.case_id, error)
    return ComparedCase(
        case_id=case.case_id,
        level=case.level,
        kind=case.kind,
        note=note,
        requirement_texts=requirement_texts,
        answers=answers,
    )


def load_compared_cases(
    models: Iterable[EvalNumbers],
    reports_folder: Path = REPORTS_FOLDER,
    cases_folder: Path = CASES_FOLDER,
) -> list[ComparedCase]:
    """Return every case with the answers of the models; a model with a broken file is left out.

    The runs are those of the given numbers, so the table and the cards speak about the same run.
    """
    first_cases: dict[str, RunCase] = {}
    answers: dict[str, dict[str, CaseAnswer]] = {}
    for numbers in models:
        try:
            run_cases = load_run_cases(numbers.run_name, reports_folder)
        except (ValueError, OSError, csv.Error) as error:
            logger.warning("the cases of eval run %s are not shown: %s", numbers.run_name, error)
            continue
        for case in run_cases:
            first_cases.setdefault(case.case_id, case)
            answers.setdefault(case.case_id, {})[numbers.model] = case.answer
    return [
        make_compared_case(case, answers[case.case_id], cases_folder)
        for case in first_cases.values()
    ]
