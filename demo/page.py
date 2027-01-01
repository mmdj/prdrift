"""The sections of the demo page, from top to bottom.

A text that comes from a model or a visitor is shown only with st.text(), st.code() and text fields,
which show it as it is. Never pass it to st.markdown(), st.html() or a label: Markdown in it could
load a picture or show a link. The other texts are our own and are committed in this repository.
"""

import base64
import logging
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Literal

import streamlit as st

from demo.case_table import make_case_table
from demo.eval_cases import load_compared_cases
from demo.eval_numbers import (
    VALUE_MARGIN,
    EvalNumbers,
    Share,
    find_best_value,
    get_model_label,
    is_clearly_different,
    load_newest_numbers,
)
from demo.limits import (
    DAILY_LIMITS,
    MAX_CALLS_PER_VISIT,
    MAX_DIFF_CHARACTERS,
    MAX_PRD_CHARACTERS,
    MAX_REQUIREMENT_CHARACTERS,
    MAX_REQUIREMENT_COUNT,
    LimitReachedError,
)
from demo.live_check import (
    LIVE_MODEL,
    LiveCheckError,
    LiveCheckRefusedError,
    clean_requirements,
    find_prd_problem,
    find_text_problem,
    is_live_check_ready,
    make_live_client,
    make_live_ledger,
    run_live_check,
    run_live_extraction,
)
from demo.measured_decisions import MEASURED_DECISIONS, MeasuredDecision
from demo.quote_check import CHECKED_REQUIREMENT, CLAIMED_PROOFS, check_claimed_proof
from demo.saved_examples import (
    AnswerStatus,
    ModelAnswer,
    SavedExample,
    ShownStatus,
    load_example,
)
from demo.saved_prds import ExtractedText, Extraction, load_extraction, read_prd
from evals.matching import is_undocumented_behaviour_right

logger = logging.getLogger(__name__)

DEMO_FOLDER = Path(__file__).parent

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
ENGLISH = "English"
# The word "Hebrew" in Hebrew.
HEBREW = "\u05e2\u05d1\u05e8\u05d9\u05ea"
# The file name of the ready PRD in every language of the switch.
PRD_NAMES = {ENGLISH: "english", HEBREW: "hebrew"}
# Only the switch of the language brings back both the PRD and its requirements.
SAVED_ANSWER_HINT = (
    "Only the ready English texts have a saved answer. To get them back, switch the PRD to Hebrew "
    "and then to English, and choose a ready bug."
)
REPOSITORY_URL = "https://github.com/mmdj/prdrift"
WINNER_MARK = '<span class="prdrift-winner" title="the best result">\N{TROPHY}</span> '
BUTTONS_PER_ROW = 3
# About as high as the four ready requirements next to it.
PRD_HEIGHT = 311

# What the model can be doing for the visitor.
RunningStep = Literal["extraction", "check"]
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
# Not a status: a status belongs to a requirement, and this code has none.
EXTRA_BEHAVIOUR_LABEL = ":yellow[:material/add_circle: **EXTRA BEHAVIOUR**]"


@dataclass(frozen=True)
class ShownResult:
    """The last answer of this visit and the texts it belongs to."""

    requirements: tuple[str, ...]
    diff: str
    answer: ModelAnswer
    # Why a saved answer is shown instead of a live one; None for a live answer.
    saved_answer_reason: str | None


@dataclass(frozen=True)
class ShownProblem:
    """Why the last click of this visit gave no answer, and the texts the model was to read."""

    texts: tuple[object, ...]
    message: str


@dataclass(frozen=True)
class ShownExtraction:
    """Where the requirements in the fields come from: the PRD and the answer to it."""

    prd: str
    extraction: Extraction


@dataclass
class FinishedCalls:
    """The answers of this visit.

    A plain object in the session. When the visitor changes something during a call, Streamlit stops
    the script at its next command, and writing to st.session_state is one; writing here is not, so a
    paid answer is never lost.
    """

    # Not in the fields yet; None after they are filled.
    new_extraction: ShownExtraction | None = None
    result: ShownResult | None = None


def show_page() -> None:
    """Draw the whole page."""
    # A file of our own: with a ":material/" icon here the visitor's browser asks Google for it.
    st.set_page_config(page_title="PRDrift", page_icon=DEMO_FOLDER / "page_icon.svg", layout="wide")
    st.html(DEMO_FOLDER / "style.css")
    numbers_by_model = load_newest_numbers()
    show_first_screen()
    show_scheme()
    show_inside()
    show_sandbox(numbers_by_model)
    show_quote_check()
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


def show_first_screen() -> None:
    """Show what the product does with one requirement and the line of code that breaks it."""
    st.title("PRDrift", anchor=False)
    st.html(
        '<p class="prdrift-lead">Tests check that code works.<br>'
        "PRDrift checks that it is what you asked for.</p>"
        '<p class="prdrift-problem">AI writes code faster than people can check it against the PRD. '
        "PRDrift does that check on every pull request and shows the reviewer where to look first.</p>"
        f'<div class="prdrift-key prdrift-languages"><div><b>Code:</b> {", ".join(CODE_LANGUAGES)}, '
        "any other language as plain text</div>"
        "<div><b>Requirements:</b> English, Hebrew and other languages</div></div>"
    )
    example = load_example_or_warn(FIRST_EXAMPLE_NAME)
    if example is not None:
        show_mismatch(example)
    st.html(
        '<nav class="prdrift-links"><a href="#try-to-break-it">Try to break it</a>'
        '<a href="#evals">See the evals</a>'
        f'<a href="{REPOSITORY_URL}" target="_blank" rel="noopener">Code on GitHub</a></nav>'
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
            st.text(status.reason, width="stretch")
        st.caption(
            f"A real answer of {get_model_label(answer.model)}, saved on {format_day(answer.answered_at)}. "
            "You can run a live check below."
        )


def show_scheme() -> None:
    """Show how the product works and what is planned, as one prepared picture."""
    st.header("How it works", anchor="how-it-works")
    description = (
        "Requirements are extracted by an AI model and approved by a person. Secrets of a pull "
        "request are hidden and its code is searched. An AI model checks both, plain code verifies "
        "the answer, and the result is a comment in the pull request. Evals measure every model. "
        "Planned: an AI agent, an MCP server, AWS and tracing, an evals gate in CI, PRD changes and "
        "comments found in Jira and Google Docs, a cheap model first, a dashboard in React."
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
    ready_prds = load_ready_prds()
    if len(ready_prds) < len(PRD_NAMES):
        st.warning("A ready PRD cannot be shown now.")
    if not ready_prds:
        return
    loaded_examples = {name: load_example_or_warn(name) for name in EXAMPLE_ICONS}
    examples = {name: example for name, example in loaded_examples.items() if example is not None}
    if not examples:
        return
    if st.session_state.get("chosen_example") not in examples:
        choose_example(next(iter(examples.values())))
        fill_ready_prd()
    finished_calls: FinishedCalls = st.session_state.setdefault("finished_calls", FinishedCalls())
    if finished_calls.new_extraction is not None:
        # Here and not right after the call: a field that is already drawn cannot be changed.
        fill_requirements(finished_calls.new_extraction)
        finished_calls.new_extraction = None
    # The step the model works on now, or None. Every button is off then: a second click would pay
    # for a second call. The text fields stay on, because Streamlit ignores the last edit of a field
    # that is switched off by the same click.
    running_step: RunningStep | None = st.session_state.get("running_step")
    is_running = running_step is not None

    st.caption(
        f"The two model buttons send your text to Anthropic ({get_model_label(LIVE_MODEL)}): do not "
        "paste anything confidential."
    )

    st.segmented_control(
        "Language of the PRD",
        tuple(ready_prds),
        default=next(iter(ready_prds)),
        required=True,
        key="prd_language",
        disabled=is_running,
        on_change=fill_ready_prd,
    )
    prd_column, requirements_column = st.columns(2)
    with prd_column.container(gap="xsmall"):
        prd = show_prd(is_running)
    with requirements_column.container(gap="xsmall"):
        requirements = show_requirement_fields(prd, is_running)

    st.markdown("**3. Plant a bug** in the pull request, or change its text yourself.")
    show_breakage_buttons(list(examples.values()), is_running)
    example = examples[st.session_state["chosen_example"]]
    st.markdown(example.explanation)
    diff = st.text_area(
        "Pull request: lines with + are new, lines with - are removed",
        key="diff_text",
        height=420,
        max_chars=MAX_DIFF_CHARACTERS,
    )

    st.markdown("**4. Ask the model** whether the code does what the requirements say.")
    st.button(
        "Check with the AI model",
        key="ask-model",
        type="primary",
        icon=":material/play_arrow:",
        width="stretch",
        disabled=is_running,
        on_click=start_step,
        args=("check",),
    )
    st.markdown(describe_calls_left())
    st.caption("A real call of the model, a few seconds.")
    if running_step is not None:
        # Before the call: one click must ask once, also when the visitor interrupts this run.
        st.session_state["running_step"] = None
        if running_step == "extraction":
            with prd_column:
                extract_from_prd(prd, finished_calls)
        else:
            check_texts(example, requirements, diff, finished_calls)
        # Draw the page again: the buttons are on and the number of checks left is new.
        st.rerun()
    # The container is always there, so a new answer does not move the blocks under it: Streamlit
    # would draw them again and close the tables the visitor has opened.
    with st.container(key="answer"):
        show_problem("problem", (requirements, diff))
        result = finished_calls.result
        if result and (result.requirements, result.diff) == (requirements, diff):
            show_result(example, result, numbers_by_model)


def show_prd(is_running: bool) -> str:
    """Show the PRD and the button that extracts its requirements; return the text."""
    st.markdown("**1. The PRD** as a product manager writes it. You can change it.")
    prd = st.text_area(
        "PRD",
        key="prd_text",
        height=PRD_HEIGHT,
        max_chars=MAX_PRD_CHARACTERS,
        label_visibility="collapsed",
    )
    st.button(
        "Extract the requirements",
        key="extract",
        icon=":material/arrow_forward:",
        help="A real call of the model. It uses one live check.",
        disabled=is_running,
        on_click=start_step,
        args=("extraction",),
    )
    show_problem("extraction_problem", (prd,))
    return prd


def show_problem(key: str, texts: tuple[object, ...]) -> None:
    """Show the message kept under the key, but only while it is about these texts."""
    problem: ShownProblem | None = st.session_state.get(key)
    if problem and problem.texts == texts:
        st.warning(problem.message)


def show_requirement_fields(prd: str, is_running: bool) -> tuple[str, ...]:
    """Show one field per requirement and return the texts that are not empty."""
    st.markdown("**2. The requirements** the model found in it. A person corrects them.")
    shown_extraction: ShownExtraction = st.session_state["extraction"]
    if prd != shown_extraction.prd:
        st.warning("These requirements are from an earlier text of the PRD. Extract them again.")
    extracted = get_fitting_requirements(shown_extraction.extraction)
    texts = []
    for number in range(1, st.session_state["requirement_count"] + 1):
        text = st.text_area(
            f"Requirement {number}",
            key=make_requirement_key(number),
            height="content",
            max_chars=MAX_REQUIREMENT_CHARACTERS,
            placeholder="An empty field is not checked",
            label_visibility="collapsed",
        )
        texts.append(text)
        # The words of the PRD prove the model's text, not what the visitor made of it.
        if number <= len(extracted) and text == extracted[number - 1].text:
            with st.container(key=f"quote-{number}"):
                st.text(f'"{extracted[number - 1].quote}"', width="stretch")
            ambiguity_reason = extracted[number - 1].ambiguity_reason
            if ambiguity_reason is not None:
                with st.container(key=f"unclear-{number}"):
                    st.text(f"Unclear: {ambiguity_reason}", width="stretch")
    st.button(
        "Add a requirement",
        key="add-requirement",
        icon=":material/add:",
        disabled=is_running or len(texts) >= MAX_REQUIREMENT_COUNT,
        on_click=add_requirement,
    )
    hidden_requirements = describe_hidden_requirements(shown_extraction.extraction)
    if hidden_requirements:
        st.caption(hidden_requirements)
    return clean_requirements(texts)


def describe_hidden_requirements(extraction: Extraction) -> str:
    """Return how many requirements are not shown and why; an empty text when all are shown."""
    facts = []
    if extraction.ungrounded_count:
        facts.append(f"{extraction.ungrounded_count} left out: no such words in the PRD")
    hidden_count = len(extraction.requirements) - len(get_fitting_requirements(extraction))
    if hidden_count > 0:
        facts.append(f"{hidden_count} more do not fit on this page")
    return " · ".join(facts)


def describe_call(answer: ModelAnswer) -> list[str]:
    """Return the model of a call, its time and its price."""
    facts = [get_model_label(answer.model), f"{answer.duration_ms / 1000:.1f} s"]
    if answer.cost_usd is not None:
        facts.append(rf"\${answer.cost_usd:.4f}")
    return facts


def get_fitting_requirements(extraction: Extraction) -> tuple[ExtractedText, ...]:
    """Return the requirements the page has room for.

    A longer one is left out whole: Streamlit would cut its end, and with it maybe the exception
    that changes its meaning.
    """
    short_requirements = [
        requirement
        for requirement in extraction.requirements
        if len(requirement.text) <= MAX_REQUIREMENT_CHARACTERS
    ]
    return tuple(short_requirements[:MAX_REQUIREMENT_COUNT])


def make_requirement_key(number: int) -> str:
    """Return the session key of the field; numbers start at 1."""
    return f"requirement_{number}"


def add_requirement() -> None:
    """Add one empty field under the others."""
    st.session_state["requirement_count"] += 1
    st.session_state[make_requirement_key(st.session_state["requirement_count"])] = ""


def start_step(step: RunningStep) -> None:
    """Remember the click: the page is drawn again with the buttons off, and then asks the model."""
    st.session_state["running_step"] = step


def choose_example(example: SavedExample) -> None:
    """Put the pull request of the example into its field; the requirements stay."""
    st.session_state["chosen_example"] = example.name
    st.session_state["diff_text"] = example.diff


def load_ready_prds() -> dict[str, ShownExtraction]:
    """Return the ready PRDs with their saved requirements by language, without the broken ones."""
    ready_prds = {}
    for language, name in PRD_NAMES.items():
        try:
            ready_prds[language] = ShownExtraction(read_prd(name), load_extraction(name))
        except ValueError, OSError:
            logger.exception("the ready PRD %s cannot be shown", name)
    return ready_prds


def fill_ready_prd() -> None:
    """Put the ready PRD in the chosen language and its saved requirements into the fields."""
    ready_prds = load_ready_prds()
    language = st.session_state.get("prd_language", next(iter(ready_prds)))
    st.session_state["prd_text"] = ready_prds[language].prd
    fill_requirements(ready_prds[language])


def fill_requirements(shown_extraction: ShownExtraction) -> None:
    """Put the extracted requirements into their fields, as many as the page allows."""
    requirements = get_fitting_requirements(shown_extraction.extraction)
    st.session_state["extraction"] = shown_extraction
    st.session_state["requirement_count"] = len(requirements)
    for number, requirement in enumerate(requirements, start=1):
        st.session_state[make_requirement_key(number)] = requirement.text


def extract_from_prd(prd: str, finished_calls: FinishedCalls) -> None:
    """Ask the model for the requirements of the PRD and keep them or the problem.

    Without a live answer a ready PRD gets its saved requirements back.
    """
    st.session_state["extraction_problem"] = None
    text_problem = find_prd_problem(prd)
    if text_problem is not None:
        st.session_state["extraction_problem"] = ShownProblem((prd,), text_problem)
        return

    def ask() -> Extraction:
        extraction = run_live_extraction(prd, make_live_client(), make_live_ledger(), DAILY_LIMITS)
        if extraction.requirements:
            finished_calls.new_extraction = ShownExtraction(prd, extraction)
        return extraction

    try:
        with st.spinner("The model reads the PRD..."):
            extraction = make_live_call(ask)
    except (LimitReachedError, LiveCheckError) as error:
        message = str(error)
        for ready_prd in load_ready_prds().values():
            if prd == ready_prd.prd:
                message += " These are the saved requirements."
                finished_calls.new_extraction = ready_prd
        st.session_state["extraction_problem"] = ShownProblem((prd,), message)
        return
    if not extraction.requirements:
        message = "The model found no requirement in this text."
        if extraction.ungrounded_count:
            message = (
                f"Requirements left out: {extraction.ungrounded_count}. The model gave them quotes "
                "that are not in the PRD."
            )
        st.session_state["extraction_problem"] = ShownProblem((prd,), message)


def get_example_requirements(example: SavedExample) -> tuple[str, ...]:
    """Return the texts of the requirements the saved answer is about."""
    return tuple(requirement.text for requirement in example.requirements)


def show_breakage_buttons(examples: list[SavedExample], is_running: bool) -> None:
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
                disabled=is_running,
                on_click=choose_example,
                args=(example,),
            )


def has_saved_answer(example: SavedExample, requirements: tuple[str, ...], diff: str) -> bool:
    """Say whether the saved answer is about these texts; it is only for the English PRD."""
    return (requirements, diff) == (get_example_requirements(example), example.diff)


def is_right_answer_known(example: SavedExample, requirements: tuple[str, ...], diff: str) -> bool:
    """Say whether the texts are ready ones; the language does not change the right answer."""
    ready_requirements = [
        tuple(requirement.text for requirement in ready_prd.extraction.requirements)
        for ready_prd in load_ready_prds().values()
    ]
    return requirements in ready_requirements and diff == example.diff


def describe_calls_left() -> str:
    """Return how many live checks this visitor can still run, or why none; empty when it is off."""
    if not is_live_check_ready():
        return ""
    if st.session_state.get("is_live_check_refused"):
        # The page has calls left, but the provider takes none: a number would promise an answer.
        return f"**The live check is not available now.** {SAVED_ANSWER_HINT}"
    visit_calls_left = max(0, MAX_CALLS_PER_VISIT - st.session_state.get("call_count", 0))
    day_calls_left = DAILY_LIMITS.count_calls_left()
    if min(visit_calls_left, day_calls_left) == 0:
        return f"**No live checks left.** {SAVED_ANSWER_HINT}"
    if day_calls_left < visit_calls_left:
        return f"**Live checks left: {day_calls_left}** today, for all visitors together"
    return f"**Live checks left: {visit_calls_left} of {MAX_CALLS_PER_VISIT}**"


def check_texts(
    example: SavedExample,
    requirements: tuple[str, ...],
    diff: str,
    finished_calls: FinishedCalls,
) -> None:
    """Ask the model and keep its answer or the problem for this visit.

    Without a live answer an unchanged example with the English PRD gets its saved one.
    """
    st.session_state["problem"] = None
    text_problem = find_text_problem(requirements, diff)
    if text_problem is not None:
        st.session_state["problem"] = ShownProblem((requirements, diff), text_problem)
        return

    def ask() -> None:
        answer = run_live_check(
            requirements, diff, make_live_client(), make_live_ledger(), DAILY_LIMITS
        )
        finished_calls.result = ShownResult(requirements, diff, answer, None)

    try:
        with st.spinner("The model reads the pull request..."):
            make_live_call(ask)
    except (LimitReachedError, LiveCheckError) as error:
        reason = str(error)
        if not has_saved_answer(example, requirements, diff):
            message = f"{reason} {SAVED_ANSWER_HINT}"
            st.session_state["problem"] = ShownProblem((requirements, diff), message)
            return
        finished_calls.result = ShownResult(requirements, diff, example.answer, reason)


def make_live_call[AnswerT](ask: Callable[[], AnswerT]) -> AnswerT:
    """Run one call of the live model when the server and the visit allow it."""
    if not is_live_check_ready():
        raise LiveCheckError("The live check is off on this server.")
    call_count = st.session_state.get("call_count", 0)
    if call_count >= MAX_CALLS_PER_VISIT:
        raise LimitReachedError(f"You have used the {MAX_CALLS_PER_VISIT} live checks of a visit.")
    st.session_state["call_count"] = call_count + 1
    st.session_state["is_live_check_refused"] = False
    try:
        return ask()
    except LimitReachedError:
        # The limit of the day refused it before a call, so the visitor keeps this check.
        st.session_state["call_count"] = call_count
        raise
    except LiveCheckRefusedError:
        st.session_state["is_live_check_refused"] = True
        raise


def show_result(
    example: SavedExample, result: ShownResult, numbers_by_model: dict[str, EvalNumbers]
) -> None:
    """Show the answer: the broken requirements, the extra behaviour, then what is done."""
    answer = result.answer
    st.subheader("What the model found", anchor=False)
    if result.saved_answer_reason is None:
        st.caption(" · ".join(["Live answer", *describe_call(answer)]))
    else:
        st.info(
            f"{result.saved_answer_reason} This is a saved answer of "
            f"{get_model_label(answer.model)} from {format_day(answer.answered_at)}."
        )

    texts = result.requirements
    expected_statuses: list[ShownStatus | None] = [None] * len(texts)
    is_ready_bug = is_right_answer_known(example, result.requirements, result.diff)
    if is_ready_bug:
        expected_statuses = [requirement.expected_status for requirement in example.requirements]
    rows = list(zip(texts, answer.statuses, expected_statuses, strict=True))
    known_example = example if is_ready_bug else None
    st.markdown(f"**{summarize_answer(answer)}**")
    for text, status, expected_status in rows:
        if status.status != "DONE":
            show_status(text, status, expected_status)
    if answer.undocumented_behaviour:
        show_extra_behaviour(known_example, answer, numbers_by_model)
    for text, status, expected_status in rows:
        if status.status == "DONE":
            show_status(text, status, expected_status)
    if not answer.undocumented_behaviour:
        show_no_extra_behaviour(known_example)
    with st.expander("What the statuses mean"):
        for shown_status, (_, _, meaning) in STATUS_LOOKS.items():
            st.markdown(f"{format_status(shown_status)}: {meaning}")
        st.markdown(
            f"{EXTRA_BEHAVIOUR_LABEL}: the code does something that no requirement asks for"
        )


def summarize_answer(answer: ModelAnswer) -> str:
    """Return how many requirements are done and how much the code does beyond them."""
    done_count = sum(status.status == "DONE" for status in answer.statuses)
    summary = f"{done_count} of {len(answer.statuses)} requirements done."
    extra_count = len(answer.undocumented_behaviour)
    if extra_count == 0:
        return summary
    noun = "extra behaviour" if extra_count == 1 else "extra behaviours"
    return f"{summary} {extra_count} {noun} nobody asked for."


def format_day(answered_at: str) -> str:
    """Return the day of an ISO 8601 time, for example "29 December 2026"."""
    answered_on = datetime.fromisoformat(answered_at)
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
        reason_column.text(text, width="stretch")
        with reason_column.container(key=f"reason-{status.req_id}"):
            st.text(status.reason, width="stretch")
        if status.diff_quote:
            code_column.code(status.diff_quote, language="python", wrap_lines=True)


def show_extra_behaviour(
    example: SavedExample | None, answer: ModelAnswer, numbers_by_model: dict[str, EvalNumbers]
) -> None:
    """Show as a card what the code does beyond the PRD; example is None after the visitor's edit."""
    reported = answer.undocumented_behaviour
    with st.container(border=True):
        label_column, text_column = st.columns([2, 8])
        label_column.markdown(EXTRA_BEHAVIOUR_LABEL)
        for behaviour in reported:
            text_column.text(behaviour, width="stretch")
        if example is not None:
            expected = example.undocumented_behaviour
            if not is_undocumented_behaviour_right(expected, reported):
                verdict = (
                    "Wrong: the model missed the planted one."
                    if expected
                    else "False alarm: nothing extra."
                )
                text_column.markdown(f":red[:material/cancel: {verdict}]")
            elif len(reported) > len(expected):
                text_column.markdown(
                    ":green[:material/check_circle: The planted one is found.] The rest is noise."
                )
            else:
                text_column.markdown(
                    ":green[:material/check_circle: The model is right: we planted this.]"
                )
        numbers = numbers_by_model.get(answer.model)
        if numbers is not None:
            share = numbers.extra_behaviour
            text_column.caption(
                f"In our evals this model is right about extra behaviour in {share.right} of "
                f"{share.total} cases."
            )


def show_no_extra_behaviour(example: SavedExample | None) -> None:
    """Say that the model found nothing beyond the PRD; example is None after the visitor's edit."""
    with st.container(border=True):
        st.markdown("**Does the code do something nobody asked for?** The model found nothing.")
        if example is not None and example.undocumented_behaviour:
            st.markdown(":red[:material/cancel: Wrong: the model missed it.]")
        elif example is not None:
            st.markdown(":green[:material/check_circle: The model is right: nothing extra here.]")


def show_quote_check() -> None:
    """Let the visitor choose the proof of a model that says DONE and see what the code decides."""
    st.header("Code checks the model", anchor="code-checks-the-model")
    st.markdown(
        "A model does not copy a line of code, it writes the line again, and in a large pull "
        "request it can make a mistake. So plain code looks for the line: **no real line, no "
        "DONE.**"
    )
    proofs = {proof.title: proof for proof in CLAIMED_PROOFS}
    title = st.segmented_control(
        "The line the model shows as its proof",
        tuple(proofs),
        default=CLAIMED_PROOFS[0].title,
        required=True,
        key="claimed_proof",
    )
    proof = proofs[title]
    status = check_claimed_proof(proof)
    claim_column, code_column, decision_column = st.columns(3)
    with claim_column.container(border=True, height="stretch"):
        st.caption("The model says")
        st.markdown(f"{format_status('DONE')}: {CHECKED_REQUIREMENT}")
        if proof.quote is None:
            st.markdown("It shows no line of code.")
        else:
            st.code(proof.quote, language="python", wrap_lines=True)
    with code_column.container(border=True, height="stretch"):
        st.caption("The pull request")
        # Without the first line, "diff --git ...": the two lines under it name the file too.
        st.code(proof.diff.partition("\n")[2], language="diff", wrap_lines=True)
    with decision_column.container(border=True, height="stretch"):
        st.caption("PRDrift answers")
        st.markdown(f"{format_status(status.status)}: {STATUS_LOOKS[status.status][2]}")
        st.markdown(proof.explanation)
    st.caption(
        "We wrote these answers; the check is the real code of the product, without a model. It "
        "proves that the line exists, not that the model understood it: for that there are the "
        "evals and a person."
    )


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
    with st.expander("Case by case: which model failed where"):
        show_cases(models)
    with st.expander("Decisions made by measuring: search, code size, reranker"):
        st.markdown(
            "Each one had its own cases, so do not compare them with the numbers above or with "
            "each other."
        )
        cards = [make_decision_card(decision) for decision in MEASURED_DECISIONS]
        st.html(f'<div class="prdrift-cards prdrift-cards-decisions">{"".join(cards)}</div>')


def show_cases(models: list[EvalNumbers]) -> None:
    """Show the answer of every model in every case; name the models whose files are unusable."""
    cases = load_compared_cases(models)
    if not cases:
        st.warning("The table of cases cannot be shown now.")
        return
    shown_models = {model for case in cases for model in case.answers}
    st.markdown(
        "**Right** means no mistake at all in the case: one wrong status is enough to make it "
        "wrong. Open a case to see what went wrong."
    )
    st.html(
        make_case_table(
            cases, [numbers.model for numbers in models if numbers.model in shown_models]
        )
    )
    hidden_labels = [
        get_model_label(numbers.model) for numbers in models if numbers.model not in shown_models
    ]
    if hidden_labels:
        st.caption(f"Cannot be shown now: {', '.join(hidden_labels)}.")


def make_decision_card(decision: MeasuredDecision) -> str:
    """Return the card of one decision: the options, the conclusion and the sources."""
    rows = [
        make_bar_row(
            option.name,
            option.detail,
            option.right / decision.total,
            f"{option.right} of {decision.total}",
        )
        for option in decision.options
    ]
    sources = escape(", ".join(decision.sources))
    return make_card(
        "rag",
        escape(decision.title),
        escape(decision.conditions),
        rows,
        f"{escape(decision.conclusion)} <small>Source: {sources}</small>",
    )


def make_bar_row(name: str, detail: str, filled_share: float, value: str) -> str:
    """Return one line of a card: a name with a detail under it, a bar and the number."""
    return (
        f'<div class="prdrift-row"><span>{escape(name)}<small>{escape(detail)}</small></span>'
        f'<span class="prdrift-bar"><i style="width:{filled_share:.0%}"></i></span>'
        f"<b>{value}</b></div>"
    )


def make_row(numbers: EvalNumbers, filled_share: float, value: str) -> str:
    """Return one model of a card: its name, a bar and the number."""
    return make_bar_row(
        get_model_label(numbers.model), f"${numbers.cost_usd:.4f} per PR", filled_share, value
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
