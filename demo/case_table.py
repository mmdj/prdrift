"""The HTML of the table "Case by case": the eval cases as rows, the models as columns.

A closed row shows only the marks; the browser opens it without a new run of the page. On a phone
the marks stand under the case, each with the name of its model (style.css).
"""

from html import escape

from demo.eval_cases import CaseAnswer, ComparedCase, Mark
from demo.eval_numbers import get_model_label
from evals.case_format import CaseKind, Level

LEVEL_TITLES: dict[Level, str] = {
    "drift": "Checking a pull request",
    "extraction": "Finding the requirements in a PRD",
}
KIND_TITLES: dict[CaseKind, str] = {
    "hand_labelled": "Written by hand",
    "negative_control": "Everything is done",
    "drop_function": "A feature is missing",
    "drop_some_parts": "A part of a feature is missing",
    "flip_rule": "A rule is changed",
    "add_unrequested_behaviour": "Extra code nobody asked for",
    "touch_unrelated_file": "Only another file is changed",
    "plant_requirement": "One more requirement in the PRD",
    "add_non_requirement": "A sentence that is not a requirement",
}
# The mark: its CSS class and icon; the word next to the icon is the mark itself.
MARK_LOOKS: dict[Mark, tuple[str, str]] = {
    "right": ("right", "\N{CHECK MARK}"),
    "wrong": ("wrong", "\N{BALLOT X}"),
    "no answer": ("silent", "\N{EMPTY SET}"),
    "not run": ("absent", "\N{EN DASH}"),
}
# A model whose run does not have the case.
ABSENT_ANSWER = CaseAnswer(mark="not run")


def make_case_table(cases: list[ComparedCase], models: list[str]) -> str:
    """Return the whole table; the models stand in the given order."""
    sections = [make_head(cases, models)]
    for level, title in LEVEL_TITLES.items():
        rows = [make_case_row(case, models) for case in cases if case.level == level]
        if rows:
            sections += [f"<h4>{title}</h4>", *rows]
    return f'<div class="prdrift-cases" style="--models:{len(models)}">{"".join(sections)}</div>'


def make_head(cases: list[ComparedCase], models: list[str]) -> str:
    """Return the names of the models, each with its number of right cases."""
    cells = []
    for model in models:
        marks = [case.answers[model].mark for case in cases if model in case.answers]
        # A case that could not be run says nothing about the quality of the model.
        run_count = len(marks) - marks.count("not run")
        cells.append(
            f"<span><b>{escape(get_model_label(model))}</b>"
            f"<small>{marks.count('right')} of {run_count} right</small></span>"
        )
    return f'<div class="prdrift-cases-head"><span></span>{"".join(cells)}</div>'


def make_case_row(case: ComparedCase, models: list[str]) -> str:
    """Return one case: the marks of all models and, folded, what each of them did wrong."""
    answers = {model: case.answers.get(model, ABSENT_ANSWER) for model in models}
    marks = "".join(make_mark(model, answer.mark) for model, answer in answers.items())
    title, subtitle = KIND_TITLES[case.kind], case.note or case.case_id
    if case.kind == "hand_labelled":
        # Many cases share this kind, so what is special in the case says more as the title.
        title, subtitle = subtitle, title
    return (
        f'<details><summary><span class="prdrift-case"><b>{escape(title)}</b>'
        f"<small>{escape(subtitle)}</small></span>{marks}</summary>"
        f"{make_case_details(case, answers)}</details>"
    )


def make_mark(model: str, mark: Mark) -> str:
    """Return one cell; the name of the model in it is seen on a phone and read by a screen reader."""
    css_class, icon = MARK_LOOKS[mark]
    return (
        f'<span class="prdrift-mark prdrift-mark-{css_class}">'
        f"<small>{escape(get_model_label(model))}</small> <b>{icon} {mark}</b></span>"
    )


def make_case_details(case: ComparedCase, answers: dict[str, CaseAnswer]) -> str:
    """Return the mistakes of each model and the texts of the requirements they are about."""
    mistakes = "".join(
        f"<li><b>{escape(get_model_label(model))}</b> {escape('; '.join(answer.problems))}</li>"
        for model, answer in answers.items()
        if answer.problems
    )
    if not mistakes:
        return "<p>No model made a mistake here.</p>"
    # A mistake about a status starts with the requirement: "REQ-002: said DONE, ...".
    mistaken_ids = {
        problem.partition(":")[0] for answer in answers.values() for problem in answer.problems
    }
    requirements = "".join(
        f"<li><b>REQ-{number:03}</b> {escape(text)}</li>"
        for number, text in enumerate(case.requirement_texts, start=1)
        if f"REQ-{number:03}" in mistaken_ids
    )
    # Two lists: first what the code should do, then who got it wrong.
    requirement_list = f'<ul class="prdrift-case-asked">{requirements}</ul>' if requirements else ""
    return f"{requirement_list}<ul>{mistakes}</ul>"
