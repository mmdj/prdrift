"""Draw the "How it works" picture as SVG files: wide and phone for the demo page, readme for GitHub.

Usage: uv run python -m demo.draw_scheme

Only what works in the code is drawn as a step; a plan stays in PLANS until its milestone is done.
"""

from html import escape
from pathlib import Path
from typing import NamedTuple

DEMO_FOLDER = Path(__file__).parent

AI_COLOUR, CODE_COLOUR, PERSON_COLOUR, TOOL_COLOUR = "#c9a0c4", "#82b4dc", "#ffc66d", "#8fbf7a"
TEXT_COLOUR, QUIET_COLOUR, LINE_COLOUR = "#dfe1e5", "#a9b7c6", "#808080"
PANEL_COLOUR, BACKGROUND_COLOUR, EVALS_COLOUR = "#3c3f41", "#2b2b2b", "#344134"
FONT = "Segoe UI, Roboto, Arial, sans-serif"


class Step(NamedTuple):
    """One box of the picture; its colour says who does the step."""

    title: str
    lines: tuple[str, ...]
    colour: str


class Plan(NamedTuple):
    """One planned feature, drawn with a dashed border."""

    title: str
    detail: str


REQUIREMENTS = Step("Requirements", ("PRD in Word or", "Markdown, Jira card"), TOOL_COLOUR)
EXTRACT = Step("Extract", ("one line per rule,", "with its exact quote"), AI_COLOUR)
APPROVE = Step("Approve", ("a person accepts", "or rejects each one"), PERSON_COLOUR)
PULL_REQUEST = Step("Pull request", ("GitHub webhook", "brings the diff"), TOOL_COLOUR)
HIDE_SECRETS = Step("Hide secrets", ("known keys are", "masked first"), CODE_COLOUR)
SEARCH = Step("Search (RAG)", ("embeddings find the", "code in a large PR"), AI_COLOUR)
CHECK = Step(
    "Check", ("a status for every", "requirement, with a", "line of code as proof"), AI_COLOUR
)
VERIFY = Step("Verify", ("no real quote,", "no DONE"), CODE_COLOUR)
COMMENT = Step("PR comment", ("done, missing,", "contradicted, extra"), TOOL_COLOUR)

LEGEND = (
    ("AI model", AI_COLOUR),
    ("plain code", CODE_COLOUR),
    ("person", PERSON_COLOUR),
    ("your tools", TOOL_COLOUR),
)
PLANS = (
    Plan("AI agent (LangGraph)", "digs into unclear cases, asks a person"),
    Plan("MCP server", "other AI tools can ask PRDrift"),
    Plan("AWS + tracing", "every step and its cost in Langfuse"),
    Plan("Evals gate in CI", "a worse prompt cannot be merged"),
    Plan("Reads the discussion", "finds PRD changes and comments in Jira and Docs"),
    Plan("Cheap model first", "a strong one only for unclear cases"),
    Plan("Dashboard in React", "statuses and open questions, one screen"),
)
PLANS_PER_ROW = 4


def draw_text(
    x: float, y: float, value: str, size: int, colour: str = TEXT_COLOUR, is_bold: bool = False
) -> str:
    """Return one line of text; y is its baseline."""
    weight = 700 if is_bold else 400
    return (
        f'<text x="{x}" y="{y}" font-family="{FONT}" font-size="{size}" font-weight="{weight}" '
        f'fill="{colour}">{escape(value)}</text>'
    )


def draw_panel(x: float, y: float, width: float, height: float, colour: str) -> str:
    """Return a filled box with round corners."""
    return f'<rect x="{x}" y="{y}" width="{width}" height="{height}" rx="8" fill="{colour}"/>'


def draw_step(x: float, y: float, width: float, height: float, step: Step) -> str:
    """Return the box of a step, its text in the middle of the height."""
    title_y = y + (height - 30 - 20 * len(step.lines)) / 2 + 20
    parts = [
        draw_panel(x, y, width, height, PANEL_COLOUR),
        f'<rect x="{x}" y="{y}" width="6" height="{height}" rx="3" fill="{step.colour}"/>',
        draw_text(x + 18, title_y, step.title, 18, step.colour, is_bold=True),
    ]
    parts += [
        draw_text(x + 18, title_y + 25 + 20 * index, line, 15)
        for index, line in enumerate(step.lines)
    ]
    return "".join(parts)


def draw_arrow(start_x: float, start_y: float, end_x: float, end_y: float) -> str:
    """Return a straight arrow."""
    return (
        f'<line x1="{start_x}" y1="{start_y}" x2="{end_x}" y2="{end_y}" '
        f'stroke="{QUIET_COLOUR}" stroke-width="2" marker-end="url(#arrow)"/>'
    )


def draw_legend(y: float, positions: tuple[int, ...]) -> str:
    """Return the legend: a coloured square and its meaning at every x position."""
    return "".join(
        f'<rect x="{x}" y="{y - 11}" width="12" height="12" rx="3" fill="{colour}"/>'
        + draw_text(x + 18, y, label, 14, QUIET_COLOUR)
        for x, (label, colour) in zip(positions, LEGEND, strict=True)
    )


def draw_plan(x: float, y: float, width: float, height: float, plan: Plan) -> str:
    """Return a planned feature: a dashed border, so nobody takes it for a finished one."""
    return (
        f'<rect x="{x}" y="{y}" width="{width}" height="{height}" rx="8" fill="none" '
        f'stroke="{LINE_COLOUR}" stroke-width="1.5" stroke-dasharray="6 5"/>'
        + draw_text(x + 16, y + 27, plan.title, 16, is_bold=True)
        + draw_text(x + 16, y + 50, plan.detail, 14, QUIET_COLOUR)
    )


def wrap_in_svg(left: int, width: int, height: int, content: str) -> str:
    """Return the whole SVG file, cut at the outer boxes so they line up with the page text."""
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{left} 0 {width} {height}">'
        '<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
        f'markerHeight="7" orient="auto"><path d="M0 0L10 5L0 10z" fill="{QUIET_COLOUR}"/>'
        f'</marker></defs><rect x="{left}" width="{width}" height="{height}" '
        f'fill="{BACKGROUND_COLOUR}"/>'
        f"{content}</svg>\n"
    )


def draw_wide_scheme() -> str:
    """Return the picture for a monitor: two rows that meet in the check."""
    width, height = 172, 104
    columns = (30, 238, 446, 660, 868, 1076)
    requirements_y, pull_request_y, result_y = 84, 222, 153
    parts = [
        draw_text(30, 46, "The model proposes, code verifies, a person decides", 24, is_bold=True),
        draw_legend(44, (853, 961, 1073, 1165)),
    ]
    rows = (
        (requirements_y, (REQUIREMENTS, EXTRACT, APPROVE)),
        (pull_request_y, (PULL_REQUEST, HIDE_SECRETS, SEARCH)),
        (result_y, (None, None, None, None, VERIFY, COMMENT)),
    )
    for y, steps in rows:
        for column, step in enumerate(steps):
            if step is None:
                continue
            x = columns[column]
            parts.append(draw_step(x, y, width, height, step))
            if step is not COMMENT:
                next_x = columns[column + 1]
                middle_y = y + height / 2
                parts.append(draw_arrow(x + width + 4, middle_y, next_x - 4, middle_y))
    parts += [
        draw_step(columns[3], requirements_y, width, 242, CHECK),
        draw_arrow(columns[3] + width + 4, 205, columns[4] - 4, 205),
        draw_panel(30, 356, 1218, 54, EVALS_COLOUR),
        draw_text(50, 390, "Evals", 18, TOOL_COLOUR, is_bold=True),
        draw_text(
            118,
            390,
            "cases with known answers: precision, recall, false alarms and $ per PR for every model",
            16,
        ),
    ]
    parts.append(draw_text(30, 452, "Coming", 16, PERSON_COLOUR, is_bold=True))
    for start in range(0, len(PLANS), PLANS_PER_ROW):
        plans = PLANS[start : start + PLANS_PER_ROW]
        y = 466 + 82 * (start // PLANS_PER_ROW)
        # The boxes of a row fill its 1218 pixels, with 18 between them.
        plan_width = (1218 + 18) / len(plans) - 18
        parts += [
            draw_plan(30 + (plan_width + 18) * index, y, plan_width, 66, plan)
            for index, plan in enumerate(plans)
        ]
    return wrap_in_svg(29, 1220, 638, "".join(parts))


def draw_phone_scheme() -> str:
    """Return the picture for a phone: the same steps from top to bottom."""
    left, right, width, height, row_step = 12, 184, 164, 92, 116
    parts = [
        draw_text(12, 30, "The model proposes,", 19, is_bold=True),
        draw_text(12, 54, "code verifies, a person decides", 19, is_bold=True),
        draw_legend(82, (12, 98, 188, 260)),
    ]
    rows = ((REQUIREMENTS, PULL_REQUEST), (EXTRACT, HIDE_SECRETS), (APPROVE, SEARCH))
    for index, steps in enumerate(rows):
        y = 100 + row_step * index
        for x, step in zip((left, right), steps, strict=True):
            parts.append(draw_step(x, y, width, height, step))
            middle_x = x + width / 2
            parts.append(draw_arrow(middle_x, y + height + 3, middle_x, y + row_step - 3))
    parts += [
        draw_step(left, 448, 336, 104, CHECK),
        draw_arrow(94, 555, 94, 573),
        draw_step(left, 576, 154, height, VERIFY),
        draw_arrow(169, 622, 191, 622),
        draw_step(194, 576, 154, height, COMMENT),
        draw_panel(12, 692, 336, 78, EVALS_COLOUR),
        draw_text(28, 719, "Evals", 18, TOOL_COLOUR, is_bold=True),
        draw_text(28, 741, "cases with known answers: precision,", 15),
        draw_text(28, 760, "recall, false alarms and $ per PR", 15),
    ]
    parts.append(draw_text(12, 800, "Coming", 16, PERSON_COLOUR, is_bold=True))
    parts += [draw_plan(12, 812 + 74 * index, 336, 64, plan) for index, plan in enumerate(PLANS)]
    return wrap_in_svg(11, 338, 1334, "".join(parts))


def draw_readme_scheme() -> str:
    """Return the picture for the README: four columns, so the text stays large on GitHub.

    GitHub shows a README about 850 pixels wide and shrinks a wider picture with its text. The plans
    are left out: the README lists them as text.
    """
    width, height = 186, 108
    columns = (12, 230, 448, 666)
    requirements_y, pull_request_y, result_y = 92, 226, 360
    middle = height / 2
    parts = [
        draw_text(12, 36, "The model proposes, code verifies, a person decides", 25, is_bold=True),
        draw_legend(68, (12, 118, 232, 312)),
    ]
    rows = (
        (requirements_y, (REQUIREMENTS, EXTRACT, APPROVE)),
        (pull_request_y, (PULL_REQUEST, HIDE_SECRETS, SEARCH)),
    )
    for y, steps in rows:
        for x, next_x, step in zip(columns[:3], columns[1:], steps, strict=True):
            parts.append(draw_step(x, y, width, height, step))
            parts.append(draw_arrow(x + width + 4, y + middle, next_x - 4, y + middle))
    check_bottom = pull_request_y + height
    check_middle = columns[3] + width / 2
    parts += [
        draw_step(columns[3], requirements_y, width, check_bottom - requirements_y, CHECK),
        draw_arrow(check_middle, check_bottom + 3, check_middle, result_y - 3),
        draw_step(columns[3], result_y, width, height, VERIFY),
        draw_arrow(columns[3] - 4, result_y + middle, columns[2] + width + 4, result_y + middle),
        draw_step(columns[2], result_y, width, height, COMMENT),
        draw_panel(columns[0], result_y, 404, height, EVALS_COLOUR),
        draw_text(columns[0] + 18, result_y + 34, "Evals", 18, TOOL_COLOUR, is_bold=True),
        draw_text(columns[0] + 18, result_y + 60, "cases with known answers: precision,", 16),
        draw_text(
            columns[0] + 18, result_y + 82, "recall, false alarms and $ per pull request", 16
        ),
    ]
    return wrap_in_svg(0, 864, 482, "".join(parts))


def main() -> None:
    """Command-line entry: write the three files."""
    pictures = {
        "wide": draw_wide_scheme(),
        "phone": draw_phone_scheme(),
        "readme": draw_readme_scheme(),
    }
    for layout, picture in pictures.items():
        path = DEMO_FOLDER / f"how_it_works_{layout}.svg"
        path.write_text(picture, encoding="utf-8", newline="\n")
        print(f"written: {path.name}")


if __name__ == "__main__":
    main()
