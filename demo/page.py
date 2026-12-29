"""The sections of the demo page, from top to bottom.

A text that comes from a model or a visitor is shown only with st.text(), st.code() and text fields,
which show it as it is. Never pass it to st.markdown(), st.html() or a label: Markdown in it could
load a picture or show a link. The other texts are our own and are committed in this repository.
"""

import base64
import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from html import escape
from pathlib import Path

import streamlit as st

from demo.eval_numbers import (
    VALUE_MARGIN,
    EvalNumbers,
    Share,
    find_best_value,
    is_clearly_different,
    load_newest_numbers,
)
from demo.limits import (
    MAX_CALLS_PER_VISIT,
    MAX_DIFF_CHARACTERS,
    MAX_REQUIREMENTS_CHARACTERS,
    DailyLimits,
    LimitReachedError,
)
from demo.live_check import (
    LIVE_MODEL,
    LiveCheckError,
    find_text_problem,
    is_live_check_ready,
    make_live_client,
    make_live_ledger,
    run_live_check,
    split_requirements,
)
from demo.saved_examples import (
    AnswerStatus,
    ModelAnswer,
    SavedExample,
    ShownStatus,
    load_example,
)
from evals.matching import is_undocumented_behaviour_right

logger = logging.getLogger(__name__)

DEMO_FOLDER = Path(__file__).parent
MODEL_LABELS = {
    "claude-opus-5-6": "Claude Opus 5.6",
    "@cf/openai/gpt-oss-120b": "gpt-oss-120b",
    "claude-sonnet-5-6": "Claude Sonnet 5.6",
    "claude-haiku-5-5": "Claude Haiku 5.5",
    "@cf/openai/gpt-oss-20b": "gpt-oss-20b",
    "@cf/zai-org/glm-4.7-flash": "GLM-4.7 Flash",
}

# The order of the buttons and their icons; the first one is also the example of the first screen.
EXAMPLE_ICONS = {
    "wrong-cap": "edit",
    "no-cap": "delete",
    "free-coffee": "local_cafe",
    "injection": "theater_comedy",
    "all-at-once": "bolt",
    "nothing-broken": "check_circle",
}
# The languages whose code the product cuts by functions (adapters/retrieval/tree_sitter_chunker.py).
CODE_LANGUAGES = ("Python", "C#", "Java", "JavaScript", "TypeScript", "Go")
WINNER_MARK = '<span class="prdrift-winner" title="the best result">\N{TROPHY}</span> '
BUTTONS_PER_ROW = 3
FIRST_EXAMPLE_NAME = "wrong-cap"
FIRST_SCREEN_REQUIREMENT = "REQ-002"

# Status: its colour and icon in Streamlit's Markdown, and what it means.
STATUS_LOOKS: dict[ShownStatus, tuple[str, str, str]] = {
    "DONE": ("green", "check_circle", "the code does what the requirement says"),
    "MISSING": ("yellow", "help", "this pull request does not do it"),
    "CONTRADICTED": ("red", "cancel", "the code does something else"),
    "NEEDS_DECISION": ("blue", "person", "unclear, a person must decide"),
    "NOT_VERIFIED": ("gray", "visibility_off", "it may be in a file the check did not read"),
}


@dataclass(frozen=True)
class ShownResult:
    """The last answer of this visit and the texts it belongs to."""

    requirements_text: str
    diff: str
    answer: ModelAnswer
    # Why a saved answer is shown instead of a live one; None for a live answer.
    saved_answer_reason: str | None


@dataclass(frozen=True)
class ShownProblem:
    """Why the last click of this visit gave no answer, and the texts it belongs to."""

    requirements_text: str
    diff: str
    message: str


def show_page() -> None:
    """Draw the whole page."""
    st.set_page_config(page_title="PRDrift", page_icon=":material/rule:", layout="wide")
    st.html(DEMO_FOLDER / "style.css")
    numbers_by_model = load_newest_numbers()
    show_first_screen(numbers_by_model)
    show_scheme()
    show_inside()
    show_sandbox(numbers_by_model)
    show_evals(numbers_by_model)
    st.caption("The shop and its code are invented.")


def load_example_or_warn(name: str) -> SavedExample | None:
    """Return the saved example, or show a message and return None when its file is unusable."""
    try:
        return load_example(name)
    except ValueError, OSError:
        logger.exception("the saved example %s cannot be shown", name)
        st.warning("This example cannot be shown now. The others still work.")
        return None


def show_first_screen(numbers_by_model: dict[str, EvalNumbers]) -> None:
    """Show what the product does with one requirement and the line of code that breaks it."""
    st.title("PRDrift", anchor=False)
    st.html(
        '<p class="prdrift-lead">Tests check that code works.<br>'
        "PRDrift checks that it is what you asked for.</p>"
        f'<div class="prdrift-key prdrift-languages"><div><b>Code:</b> {", ".join(CODE_LANGUAGES)}, '
        "any other language as plain text</div>"
        "<div><b>Requirements:</b> English, Hebrew and other languages</div></div>"
    )
    example = load_example_or_warn(FIRST_EXAMPLE_NAME)
    if example is not None:
        show_mismatch(example)
    st.html(
        '<nav class="prdrift-links"><a href="#try-to-break-it">Try to break it</a>'
        '<a href="#evals">See the evals</a></nav>'
    )
    numbers = numbers_by_model.get(LIVE_MODEL)
    if numbers is not None:
        st.caption(
            f"{get_model_label(LIVE_MODEL)} finds {numbers.found_gaps.right} of "
            rf"{numbers.found_gaps.total} planted gaps at \${numbers.cost_usd:.4f} per pull request."
        )


def show_mismatch(example: SavedExample) -> None:
    """Show one requirement next to the code and the status a model gave it."""
    requirement = next(
        requirement
        for requirement in example.requirements
        if requirement.req_id == FIRST_SCREEN_REQUIREMENT
    )
    answer = example.answer
    status = next(status for status in answer.statuses if status.req_id == requirement.req_id)
    _, _, meaning = STATUS_LOOKS[status.status]
    with st.container(border=True, key="first-example"):
        st.markdown("**Example:** one requirement of a small shop and the code written for it")
        requirement_column, code_column = st.columns(2)
        with requirement_column.container(border=True, height="stretch"):
            st.caption("The PRD says")
            st.markdown(f"**{requirement.text}**")
        with code_column.container(border=True, height="stretch"):
            st.caption("The pull request does")
            st.code(status.diff_quote or "", language="python")
        with st.container(border=True):
            st.caption("PRDrift answers")
            st.markdown(f"{format_status(status.status)}: {meaning}")
            st.text(status.reason)
        st.caption(
            f"A real answer of {get_model_label(answer.model)}, saved on {format_day(answer)}. "
            "You can run a live check below."
        )


def show_scheme() -> None:
    """Show how the product works and what is planned, as one prepared picture."""
    st.header("How it works", anchor="how-it-works")
    description = (
        "Requirements are extracted by an AI model and approved by a person. Secrets of a pull "
        "request are hidden and its code is searched. An AI model checks both, plain code verifies "
        "the answer, and the result is a comment in the pull request. Evals measure every model. "
        "Planned: an AI agent, an MCP server, AWS and tracing, changes found in Jira and Google "
        "Docs, an evals gate in CI, a cheap model first, a dashboard in React."
    )
    st.html(
        "".join(
            f'<img class="prdrift-scheme prdrift-scheme-{layout}" alt="{description}" '
            f'src="{read_picture(f"how_it_works_{layout}.svg")}">'
            for layout in ("wide", "phone")
        )
    )


def read_picture(file_name: str) -> str:
    """Return the SVG file as a data address, so the page needs no other server for it."""
    picture = (DEMO_FOLDER / file_name).read_bytes()
    return "data:image/svg+xml;base64," + base64.b64encode(picture).decode("ascii")


def show_inside() -> None:
    """Show the technologies as six short cards: what works today and what is planned."""
    st.header("What is inside", anchor="what-is-inside")
    st.html(DEMO_FOLDER / "inside.html")


def show_sandbox(numbers_by_model: dict[str, EvalNumbers]) -> None:
    """Let the visitor break the shop, edit its texts and ask a model about them."""
    st.header("Try to break it", anchor="try-to-break-it")
    st.markdown("**1. Plant a bug** in the pull request of a small shop.")
    loaded_examples = {name: load_example_or_warn(name) for name in EXAMPLE_ICONS}
    examples = {name: example for name, example in loaded_examples.items() if example is not None}
    if not examples:
        return
    if st.session_state.get("chosen_example") not in examples:
        choose_example(next(iter(examples.values())))
    show_breakage_buttons(list(examples.values()))
    example = examples[st.session_state["chosen_example"]]
    st.markdown(example.explanation)

    st.markdown("**2. Or change the texts yourself:** a number, a word, a whole line.")
    requirements_column, code_column = st.columns([2, 3])
    requirements_text = requirements_column.text_area(
        "Requirements, one per line",
        key="requirements_text",
        height=420,
        max_chars=MAX_REQUIREMENTS_CHARACTERS,
    )
    diff = code_column.text_area(
        "Pull request: lines with + are new, lines with - are removed",
        key="diff_text",
        height=420,
        max_chars=MAX_DIFF_CHARACTERS,
    )

    st.markdown("**3. Ask the model** whether the code does what the requirements say.")
    is_checking = st.session_state.get("is_checking", False)
    # Off while the model answers: a second click would start and pay for a second call.
    st.button(
        "Check with the AI model",
        key="ask-model",
        type="primary",
        icon=":material/play_arrow:",
        width="stretch",
        disabled=is_checking,
        on_click=start_checking,
    )
    st.markdown(describe_calls_left())
    st.caption(
        f"A real call of {get_model_label(LIVE_MODEL)}, a few seconds. Your text "
        "goes to Anthropic: do not paste anything confidential."
    )
    if is_checking:
        # Before the call: one click must ask once, also when the visitor interrupts this run.
        st.session_state["is_checking"] = False
        check_texts(example, requirements_text, diff)
        # Draw the page again: the button is on and the number of checks left is new.
        st.rerun()
    # A message or an answer about an earlier text would mislead, so any change hides it.
    problem: ShownProblem | None = st.session_state.get("problem")
    if problem and (problem.requirements_text, problem.diff) == (requirements_text, diff):
        st.warning(problem.message)
    result: ShownResult | None = st.session_state.get("result")
    if result and (result.requirements_text, result.diff) == (requirements_text, diff):
        show_result(example, result, numbers_by_model)


def start_checking() -> None:
    """Remember the click: the page is drawn again with the button off, and then asks the model."""
    st.session_state["is_checking"] = True


def choose_example(example: SavedExample) -> None:
    """Put the texts of the example into the two text fields."""
    st.session_state["chosen_example"] = example.name
    st.session_state["requirements_text"] = make_requirements_text(example)
    st.session_state["diff_text"] = example.diff


def make_requirements_text(example: SavedExample) -> str:
    """Return the requirements of the example, one per line."""
    return "\n".join(requirement.text for requirement in example.requirements)


def show_breakage_buttons(examples: list[SavedExample]) -> None:
    """Show one coloured button per breakage, in rows."""
    for start in range(0, len(examples), BUTTONS_PER_ROW):
        columns = st.columns(BUTTONS_PER_ROW)
        for column, example in zip(columns, examples[start:], strict=False):
            is_chosen = example.name == st.session_state["chosen_example"]
            column.button(
                example.title,
                key=f"break-{example.name}",
                type="primary" if is_chosen else "secondary",
                icon=f":material/{EXAMPLE_ICONS[example.name]}:",
                help=example.explanation,
                width="stretch",
                on_click=choose_example,
                args=(example,),
            )


@st.cache_resource
def get_daily_limits() -> DailyLimits:
    """Return the one counter of all visitors of this server."""
    return DailyLimits()


def is_unchanged(example: SavedExample, requirements_text: str, diff: str) -> bool:
    """Say whether the texts are still those of the example, so its right answer is known."""
    return (requirements_text, diff) == (make_requirements_text(example), example.diff)


def describe_calls_left() -> str:
    """Return how many live checks this visitor can still run; empty when the check is off."""
    if not is_live_check_ready():
        return ""
    visit_calls_left = max(0, MAX_CALLS_PER_VISIT - st.session_state.get("call_count", 0))
    day_calls_left = get_daily_limits().count_calls_left()
    if min(visit_calls_left, day_calls_left) == 0:
        return "**No live checks left.** The ready bugs above still show a saved answer."
    if day_calls_left < visit_calls_left:
        return f"**Live checks left: {day_calls_left}** today, for all visitors together"
    return f"**Live checks left: {visit_calls_left} of {MAX_CALLS_PER_VISIT}**"


def check_texts(example: SavedExample, requirements_text: str, diff: str) -> None:
    """Ask the model and keep its answer or the problem for this visit.

    Without a live answer an unchanged example gets its saved one.
    """
    st.session_state["problem"] = None
    text_problem = find_text_problem(requirements_text, diff)
    if text_problem is not None:
        st.session_state["problem"] = ShownProblem(requirements_text, diff, text_problem)
        return
    try:
        with st.spinner("The model reads the pull request..."):
            answer = ask_live_model(requirements_text, diff)
    except (LimitReachedError, LiveCheckError) as error:
        reason = str(error)
        if not is_unchanged(example, requirements_text, diff):
            message = f"{reason} The ready bugs above still show a saved answer."
            st.session_state["problem"] = ShownProblem(requirements_text, diff, message)
            return
        st.session_state["result"] = ShownResult(requirements_text, diff, example.answer, reason)
        return
    st.session_state["result"] = ShownResult(requirements_text, diff, answer, None)


def ask_live_model(requirements_text: str, diff: str) -> ModelAnswer:
    """Run one live check when the server and the visit allow it."""
    if not is_live_check_ready():
        raise LiveCheckError("The live check is off on this server.")
    call_count = st.session_state.get("call_count", 0)
    if call_count >= MAX_CALLS_PER_VISIT:
        raise LimitReachedError(f"You have used the {MAX_CALLS_PER_VISIT} live checks of a visit.")
    st.session_state["call_count"] = call_count + 1
    try:
        return run_live_check(
            requirements_text, diff, make_live_client(), make_live_ledger(), get_daily_limits()
        )
    except LimitReachedError:
        # The limit of the day refused it before a call, so the visitor keeps this check.
        st.session_state["call_count"] = call_count
        raise


def show_result(
    example: SavedExample, result: ShownResult, numbers_by_model: dict[str, EvalNumbers]
) -> None:
    """Show the answer: the problems first, then what is done, then the extra behaviour."""
    answer = result.answer
    st.subheader("What the model found", anchor=False)
    facts = [get_model_label(answer.model), f"{answer.duration_ms / 1000:.1f} s"]
    if answer.cost_usd is not None:
        facts.append(rf"\${answer.cost_usd:.4f}")
    if result.saved_answer_reason is None:
        st.caption(" · ".join(["Live answer", *facts]))
    else:
        st.info(
            f"{result.saved_answer_reason} This is a saved answer of "
            f"{get_model_label(answer.model)} from {format_day(answer)}."
        )

    texts = split_requirements(result.requirements_text)
    expected_statuses: list[ShownStatus | None] = [None] * len(texts)
    is_right_answer_known = is_unchanged(example, result.requirements_text, result.diff)
    if is_right_answer_known:
        expected_statuses = [requirement.expected_status for requirement in example.requirements]
    rows = list(zip(texts, answer.statuses, expected_statuses, strict=True))
    # sorted() keeps the order inside each group: False comes before True.
    for text, status, expected_status in sorted(rows, key=lambda row: row[1].status == "DONE"):
        show_status(text, status, expected_status)
    show_extra_behaviour(example if is_right_answer_known else None, answer, numbers_by_model)
    with st.expander("What the statuses mean"):
        for shown_status, (_, _, meaning) in STATUS_LOOKS.items():
            st.markdown(f"{format_status(shown_status)}: {meaning}")


def format_day(answer: ModelAnswer) -> str:
    """Return the day of the answer, for example "29 December 2026"."""
    answered_on = datetime.fromisoformat(answer.answered_at)
    return f"{answered_on.day} {answered_on:%B %Y}"


def format_status(status: ShownStatus) -> str:
    """Return the status as coloured Markdown with an icon."""
    colour, icon, _ = STATUS_LOOKS[status]
    return f":{colour}[:material/{icon}: **{status.replace('_', ' ')}**]"


def show_status(text: str, status: AnswerStatus, expected_status: ShownStatus | None) -> None:
    """Show one requirement as a card: the status, the reason and the line of code."""
    with st.container(border=True):
        status_column, reason_column, code_column = st.columns([2, 4, 4])
        status_column.markdown(format_status(status.status))
        if expected_status is not None and status.status != expected_status:
            status_column.markdown(f":red[Wrong answer.] Right: {format_status(expected_status)}")
        reason_column.text(text)
        with reason_column.container(key=f"reason-{status.req_id}"):
            st.text(status.reason)
        if status.diff_quote:
            code_column.code(status.diff_quote, language="python", wrap_lines=True)


def show_extra_behaviour(
    example: SavedExample | None, answer: ModelAnswer, numbers_by_model: dict[str, EvalNumbers]
) -> None:
    """Show what the code does that nobody asked for; example is None after the visitor's edit."""
    reported = answer.undocumented_behaviour
    with st.container(border=True):
        st.markdown("**Does the code do something nobody asked for?**")
        for behaviour in reported:
            st.text(f"• {behaviour}")
        if not reported:
            st.markdown("The model found nothing like that.")
        if example is not None:
            expected = example.undocumented_behaviour
            if not is_undocumented_behaviour_right(expected, reported):
                verdict = (
                    "Wrong: the model missed it." if expected else "False alarm: nothing extra."
                )
                st.markdown(f":red[:material/cancel: {verdict}]")
            elif len(reported) > len(expected):
                st.markdown(
                    ":green[:material/check_circle: The planted one is found.] The rest is noise."
                )
            else:
                st.markdown(":green[:material/check_circle: Right.]")
        numbers = numbers_by_model.get(answer.model)
        if reported and numbers is not None:
            share = numbers.extra_behaviour
            st.caption(
                f"In our evals this model is right on this question in {share.right} of "
                f"{share.total} cases."
            )


def get_model_label(model: str) -> str:
    """Return the short name of the model."""
    return MODEL_LABELS.get(model, model)


def show_evals(numbers_by_model: dict[str, EvalNumbers]) -> None:
    """Show where the models differ on the labelled cases, and where they do not."""
    st.header("Evals: which model is worth its price?", anchor="evals")
    if not numbers_by_model:
        st.warning("The eval reports cannot be shown now.")
        return
    # From the cheapest to the most expensive.
    models = sorted(numbers_by_model.values(), key=lambda numbers: numbers.cost_usd)
    case_count = max(numbers.case_count for numbers in models)
    st.markdown(
        f"Every model gets the same {case_count} cases with known answers, through the same code as "
        "a real check."
    )
    st.html(make_best_value_card(models))
    cards = [
        make_share_card(
            "Extra behaviour",
            "Does the code do something nobody asked for? Right answers, yes or no.",
            models,
            [numbers.extra_behaviour for numbers in models],
        ),
        make_false_alarm_card(models),
        make_share_card(
            "Gaps found",
            "Requirements that the code misses or breaks, and the model noticed.",
            models,
            [numbers.found_gaps for numbers in models],
        ),
        make_share_card(
            "Requirements read",
            "Lines the model took from a PRD as requirements that really are requirements.",
            models,
            [numbers.right_requirements for numbers in models],
        ),
        make_time_card(models),
        make_price_card(models),
    ]
    st.html(f'<div class="prdrift-cards prdrift-cards-evals">{"".join(cards)}</div>')
    st.caption("The cases are invented, their code is in Python, with one run per model.")


def make_row(numbers: EvalNumbers, filled_share: float, value: str) -> str:
    """Return one model of a card: its name, a bar and the number."""
    price = f"${numbers.cost_usd:.4f} per PR"
    return (
        f'<div class="prdrift-row"><span>{escape(get_model_label(numbers.model))}'
        f"<small>{price}</small></span>"
        f'<span class="prdrift-bar"><i style="width:{filled_share:.0%}"></i></span>'
        f"<b>{value}</b></div>"
    )


def mark_winners(values: Sequence[float], texts: list[str]) -> list[str]:
    """Return the texts with a cup at the lowest value; no cup when all values are equal."""
    best_value = min(values)
    if best_value == max(values):
        return texts
    return [
        f"{WINNER_MARK}{text}" if value == best_value else text
        for value, text in zip(values, texts, strict=True)
    ]


def make_card(kind: str, title: str, question: str, rows: list[str], verdict: str = "") -> str:
    """Return one eval card; kind picks its colour in style.css."""
    verdict_html = f'<p class="prdrift-verdict">{verdict}</p>' if verdict else ""
    return (
        f'<section class="prdrift-card prdrift-{kind}"><h3>{title}</h3><p>{question}</p>'
        f"{''.join(rows)}{verdict_html}</section>"
    )


def make_share_card(
    title: str, question: str, models: list[EvalNumbers], shares: list[Share]
) -> str:
    """Return a card that compares one share of all models and says if the difference is real."""
    # The highest share wins, so the lowest negative one gets the cup.
    texts = mark_winners(
        [-share.right / share.total for share in shares],
        [f"{share.right} of {share.total}" for share in shares],
    )
    rows = [
        make_row(numbers, share.right / share.total, text)
        for numbers, share, text in zip(models, shares, texts, strict=True)
    ]
    if is_clearly_different(shares):
        return make_card(
            "security", title, question, rows, "<b>A real difference</b>, more than luck explains."
        )
    return make_card("evals", title, question, rows, "A small lead: it can be luck.")


def make_false_alarm_card(models: list[EvalNumbers]) -> str:
    """Return the card of the false alarms on correct pull requests."""
    most_alarms = max(numbers.false_alarm_count for numbers in models) or 1
    case_count = max(numbers.correct_pull_request_count for numbers in models)
    # A model that gave no usable answer about one of them cannot win with "no complaints".
    counts = [
        numbers.false_alarm_count if numbers.correct_pull_request_count == case_count else math.inf
        for numbers in models
    ]
    texts = mark_winners(
        counts, ["no answer" if count == math.inf else str(count) for count in counts]
    )
    rows = [
        make_row(numbers, numbers.false_alarm_count / most_alarms, text)
        for numbers, text in zip(models, texts, strict=True)
    ]
    return make_card(
        "agents",
        "False alarms",
        f"Complaints about {case_count} correct pull requests. Fewer is better.",
        rows,
    )


def make_best_value_card(models: list[EvalNumbers]) -> str:
    """Return the wide card with the overall winner: good enough for the lowest price."""
    best_value = find_best_value(models)
    rows = [
        make_row(
            numbers,
            numbers.quality,
            (WINNER_MARK if numbers is best_value else "") + f"{numbers.quality:.0%}",
        )
        for numbers in models
    ]
    return make_card(
        "winner",
        f"Best value for money: {escape(get_model_label(best_value.model))}",
        "Quality: the average of extra behaviour, gaps found and requirements read. The winner is "
        f"the cheapest model within {VALUE_MARGIN * 100:.0f} points of the best quality.",
        rows,
    )


def make_time_card(models: list[EvalNumbers]) -> str:
    """Return the card of the time one pull request takes."""
    seconds = [numbers.median_seconds for numbers in models]
    texts = mark_winners(seconds, [f"{value:.1f} s" for value in seconds])
    rows = [
        make_row(numbers, numbers.median_seconds / max(seconds), text)
        for numbers, text in zip(models, texts, strict=True)
    ]
    return make_card("llm", "Time", "Seconds for one pull request. Fewer is better.", rows)


def make_price_card(models: list[EvalNumbers]) -> str:
    """Return the card of the price of one pull request."""
    prices = [numbers.cost_usd for numbers in models]
    texts = mark_winners(prices, [f"${price:.4f}" for price in prices])
    rows = [
        make_row(numbers, price / max(prices), text)
        for numbers, price, text in zip(models, prices, texts, strict=True)
    ]
    return make_card(
        "backend",
        "Price",
        "Dollars for one pull request, without any free allowance. Less is better.",
        rows,
    )
