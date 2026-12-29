"""The page runs from top to bottom without a browser, a key or a network."""

import json
import re
import socket
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from demo import page, saved_examples
from demo.draw_scheme import draw_phone_scheme, draw_wide_scheme
from demo.eval_numbers import load_newest_numbers
from demo.limits import (
    MAX_CALLS_PER_DAY,
    MAX_CALLS_PER_VISIT,
    DailyLimits,
    LimitReachedError,
)
from demo.saved_examples import load_example
from prdrift.adapters.llm.factory import ANTHROPIC_API_KEY_VARIABLE
from prdrift.adapters.retrieval.tree_sitter_chunker import DEFINITION_KINDS
from prdrift.application.accounting import JsonLinesLedger
from prdrift.application.llm_client import LLMTimeoutError
from tests.fakes import FakeLLMClient

DEMO_FOLDER = Path(__file__).parents[1]
REPOSITORY_FOLDER = DEMO_FOLDER.parent
# "The discount is up to 50" in Hebrew.
HEBREW_RULE = "\u05d4\u05e0\u05d7\u05d4 \u05e2\u05d3 50"
HOSTILE_TEXT = (
    "![x](https://evil.example/x.png) <script>alert(1)</script> [click](https://evil.example)"
)


@pytest.fixture(autouse=True)
def refuse_the_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail on any connection to another computer (autouse: no test of the page may need one).

    This computer is allowed: on Windows every event loop, Streamlit's too, connects to itself.
    """
    connect = socket.socket.connect

    def connect_only_here(self: socket.socket, address: Any) -> None:
        if address[0] not in ("127.0.0.1", "::1"):
            raise AssertionError(f"the page opened a connection to {address}")
        connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect_only_here)


@pytest.fixture(autouse=True)
def start_without_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start every test with the live check off and no calls counted."""
    monkeypatch.delenv(ANTHROPIC_API_KEY_VARIABLE, raising=False)
    monkeypatch.setattr(page, "DAILY_LIMITS", DailyLimits())


def use_fake_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: Exception | None = None
) -> FakeLLMClient:
    """Turn the live check on with a model that calls every requirement missing."""
    answer = {
        "statuses": [
            {"req_id": f"REQ-{number:03d}", "status": "MISSING", "reason": HOSTILE_TEXT}
            for number in range(1, 5)
        ],
        "undocumented_behaviour": [HOSTILE_TEXT],
    }
    client = FakeLLMClient(json.dumps(answer), error=error)
    monkeypatch.setattr(page, "is_live_check_ready", lambda: True)
    monkeypatch.setattr(page, "make_live_client", lambda: client)
    monkeypatch.setattr(page, "make_live_ledger", lambda: JsonLinesLedger(tmp_path / "l.jsonl"))
    return client


def run_page() -> AppTest:
    """Run the page once and check that nothing on it failed."""
    app = AppTest.from_file(str(DEMO_FOLDER / "streamlit_app.py"), default_timeout=30).run()
    assert not app.exception
    return app


def read_markdown(app: AppTest) -> str:
    """Return every Markdown text of the page."""
    return "\n".join(
        [*(item.value for item in app.markdown), *(item.value for item in app.caption)]
    )


def test_first_screen_shows_a_gap_and_not_a_list_of_done():
    app = run_page()

    assert app.title[0].value == "PRDrift"
    assert app.markdown[1].value == "**The discount is never more than 50.**"
    assert app.code[0].value == "return min(discount, 100)"
    assert "CONTRADICTED" in app.markdown[2].value
    assert "finds 19 of 21 planted gaps" in read_markdown(app)


@pytest.mark.parametrize("name", page.EXAMPLE_ICONS)
def test_every_breakage_fills_the_text_fields(name: str):
    app = run_page()

    app.button(key=f"break-{name}").click().run()

    assert not app.exception
    example = load_example(name)
    assert example.explanation in read_markdown(app)
    assert app.text_area(key="diff_text").value == example.diff
    assert (app.text_area(key="requirements_text").value or "").splitlines() == [
        requirement.text for requirement in example.requirements
    ]


def test_no_answer_is_shown_before_the_visitor_asks():
    assert "What the model found" not in [item.value for item in run_page().subheader]


def test_live_check_sends_the_edited_texts_and_shows_the_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    client = use_fake_model(monkeypatch, tmp_path)
    app = run_page()
    app.text_area(key="requirements_text").set_value("- The discount is never more than 70.")
    app.text_area(key="diff_text").set_value("+return min(discount, 71)")

    app.button(key="ask-model").click().run()

    assert not app.exception
    [prompt] = client.prompts
    assert "never more than 70" in prompt
    assert "min(discount, 71)" in prompt
    assert "Live answer" in read_markdown(app)
    # Nobody knows the right answer to the visitor's own text.
    assert "Wrong" not in read_markdown(app)
    assert "False alarm:" not in read_markdown(app)


def test_wrong_answers_about_a_ready_bug_are_marked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    use_fake_model(monkeypatch, tmp_path)
    app = run_page()

    app.button(key="ask-model").click().run()

    markdown = read_markdown(app)
    assert markdown.count("Wrong answer.") == 4
    assert "False alarm: nothing extra." in markdown


def test_answer_is_hidden_after_the_text_changes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    use_fake_model(monkeypatch, tmp_path)
    app = run_page()
    app.button(key="ask-model").click().run()
    assert "Live answer" in read_markdown(app)

    app.text_area(key="diff_text").set_value("+another line").run()

    assert "Live answer" not in read_markdown(app)


def test_ready_bug_gets_a_saved_answer_when_the_live_check_is_off():
    app = run_page()

    app.button(key="ask-model").click().run()

    assert "The live check is off on this server." in app.info[0].value
    assert "saved answer of Claude Opus 5.6 from 29 December 2026" in app.info[0].value


def test_own_text_gets_no_saved_answer_when_the_live_check_is_off():
    app = run_page()
    app.text_area(key="diff_text").set_value("+another line")

    app.button(key="ask-model").click().run()

    assert "The live check is off" in app.warning[0].value
    assert not app.info


def test_failed_call_shows_our_words_and_the_saved_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    use_fake_model(monkeypatch, tmp_path, LLMTimeoutError("cloudflare", "secret-name", 90))
    app = run_page()

    app.button(key="ask-model").click().run()

    assert "did not answer in time" in app.info[0].value
    assert "secret-name" not in app.info[0].value


def test_visit_has_its_own_limit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = use_fake_model(monkeypatch, tmp_path)
    app = run_page()

    for _ in range(MAX_CALLS_PER_VISIT + 1):
        app.button(key="ask-model").click().run()

    assert len(client.prompts) == MAX_CALLS_PER_VISIT
    assert f"the {MAX_CALLS_PER_VISIT} live checks of a visit" in app.info[0].value


def test_used_up_day_stops_every_visitor(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = use_fake_model(monkeypatch, tmp_path)
    limits = page.DAILY_LIMITS
    with pytest.raises(LimitReachedError):
        while True:
            limits.reserve_call()
    app = run_page()

    app.button(key="ask-model").click().run()

    assert client.prompts == []
    assert "used up" in app.info[0].value


def test_click_refused_by_the_day_does_not_use_a_check_of_the_visit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    use_fake_model(monkeypatch, tmp_path)
    limits = page.DAILY_LIMITS
    calls = []
    while limits.count_calls_left() > 0:
        calls.append(limits.reserve_call())
    app = run_page()
    app.button(key="ask-model").click().run()

    for call in calls:
        limits.set_real_price(call, 0)

    assert f"Live checks left: {MAX_CALLS_PER_VISIT} of" in read_markdown(app.run())


def test_button_is_off_only_while_the_model_answers(monkeypatch: pytest.MonkeyPatch):
    # The page stops where the model would answer, so the test sees it as the visitor does then.
    monkeypatch.setattr(page, "check_texts", lambda *arguments: st.stop())
    app = run_page()

    app.button(key="ask-model").click().run()
    assert app.button(key="ask-model").disabled

    app.run()
    assert not app.button(key="ask-model").disabled


def test_one_click_asks_the_model_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = use_fake_model(monkeypatch, tmp_path)
    app = run_page()

    app.button(key="ask-model").click().run()

    assert len(client.prompts) == 1
    assert not app.button(key="ask-model").disabled


def test_button_is_on_again_after_an_unexpected_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    use_fake_model(monkeypatch, tmp_path, RuntimeError("bug"))
    app = run_page()
    app.button(key="ask-model").click().run()
    assert app.exception

    app.run()

    assert not app.exception
    assert not app.button(key="ask-model").disabled


def test_problem_is_hidden_after_the_text_changes():
    app = run_page()
    app.text_area(key="diff_text").set_value(" ")
    app.button(key="ask-model").click().run()
    assert [warning.value for warning in app.warning] == ["The pull request is empty."]

    app.text_area(key="diff_text").set_value("+another line").run()

    assert not app.warning


def test_browser_cannot_reset_the_limit_of_the_day(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = use_fake_model(monkeypatch, tmp_path)
    while page.DAILY_LIMITS.count_calls_left() > 0:
        page.DAILY_LIMITS.reserve_call()

    # What Streamlit does when any browser sends it a "clear_cache" message.
    st.cache_data.clear()
    st.cache_resource.clear()
    run_page().button(key="ask-model").click().run()

    assert client.prompts == []


def test_empty_requirements_are_refused_before_a_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    client = use_fake_model(monkeypatch, tmp_path)
    app = run_page()
    app.text_area(key="requirements_text").set_value(" \n - \n")

    app.button(key="ask-model").click().run()

    assert [warning.value for warning in app.warning] == ["Write at least one requirement."]
    assert client.prompts == []


@pytest.mark.parametrize(
    "break_file",
    [
        lambda text: "{",
        lambda text: text.replace('"status": "MISSING"', '"status": "NOT_IN_THIS_PR"'),
        lambda text: text.replace(
            '"req_id": "REQ-004",\n        "status"', '"req_id": "X", "status"'
        ),
    ],
    ids=["not JSON", "unknown status", "missing status"],
)
def test_broken_example_file_hides_only_that_example(
    break_file: Callable[[str], str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    for path in saved_examples.EXAMPLES_FOLDER.glob("*.json"):
        text = path.read_text(encoding="utf-8")
        if path.stem == "injection":
            assert break_file(text) != text
            text = break_file(text)
        (tmp_path / path.name).write_text(text, encoding="utf-8")
    monkeypatch.setattr(saved_examples, "EXAMPLES_FOLDER", tmp_path)

    app = run_page()

    assert [warning.value for warning in app.warning] == [
        "This example cannot be shown now. The others still work."
    ]
    shown_names = {
        button.key.removeprefix("break-")
        for button in app.button
        if button.key and button.key.startswith("break-")
    }
    assert shown_names == page.EXAMPLE_ICONS.keys() - {"injection"}


def test_text_of_a_model_or_a_visitor_is_never_markdown_or_html(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    use_fake_model(monkeypatch, tmp_path)
    app = run_page()
    app.text_area(key="requirements_text").set_value(HOSTILE_TEXT)

    app.button(key="ask-model").click().run()

    # The visitor's requirement, the model's reason and the extra behaviour it reports.
    shown_texts = [text.value for text in app.text]
    assert sum(HOSTILE_TEXT in text for text in shown_texts) == 3
    assert "evil.example" not in read_markdown(app)
    assert all("evil.example" not in str(item.proto) for item in app.get("html"))
    assert all("evil.example" not in expander.label for expander in app.expander)


def test_evals_name_the_real_difference_between_the_models():
    evals_html = next(
        str(item.proto) for item in run_page().get("html") if "Extra behaviour" in str(item.proto)
    )

    assert "6 of 15" in evals_html
    assert "14 of 15" in evals_html
    assert "A real difference" in evals_html
    assert "A small lead" in evals_html


def test_hebrew_requirement_is_checked_and_shown_as_it_is(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    client = use_fake_model(monkeypatch, tmp_path)
    app = run_page()
    app.text_area(key="requirements_text").set_value(HEBREW_RULE)

    app.button(key="ask-model").click().run()

    assert HEBREW_RULE in client.prompts[0]
    assert HEBREW_RULE in [text.value for text in app.text]


def test_only_the_code_field_keeps_one_direction():
    # A browser draws the direction, so the test can only see that the rule is there.
    style = (DEMO_FOLDER / "style.css").read_text(encoding="utf-8")
    [selectors] = re.findall(r"([^{}]+)\{\s*unicode-bidi: plaintext", style)

    assert ".st-key-requirements_text textarea" in selectors
    assert '[data-testid="stText"]' in selectors
    assert "diff_text" not in selectors


def test_page_code_never_turns_off_the_html_protection():
    for path in DEMO_FOLDER.glob("*.py"):
        assert "unsafe_allow" not in path.read_text(encoding="utf-8")


def test_best_value_card_names_the_overall_winner():
    pages = [str(item.proto) for item in run_page().get("html")]

    assert any("Best value for money: Claude Haiku 5.5" in page_html for page_html in pages)


def test_model_without_an_answer_does_not_win_the_false_alarms():
    models = list(load_newest_numbers().values())
    silent = models[0].model_copy(
        update={"false_alarm_count": 0, "correct_pull_request_count": 1, "model": "silent"}
    )
    complaining = models[0].model_copy(
        update={"false_alarm_count": 3, "correct_pull_request_count": 2, "model": "complaining"}
    )

    card = page.make_false_alarm_card([silent, complaining])

    assert "<b>no answer</b>" in card
    assert f"<b>{page.WINNER_MARK}3</b>" in card


def test_cup_marks_the_best_value_and_a_draw_has_none():
    texts = page.mark_winners([5, 0, 0], ["a", "b", "c"])

    assert texts == ["a", f"{page.WINNER_MARK}b", f"{page.WINNER_MARK}c"]
    assert page.mark_winners([1, 1], ["a", "b"]) == ["a", "b"]


def test_named_code_languages_are_those_the_product_knows():
    names = {language.lower().replace("#", "sharp") for language in page.CODE_LANGUAGES}

    # TSX is TypeScript with markup, so the page does not name it.
    assert names == DEFINITION_KINDS.keys() - {"tsx"}


def test_cards_of_the_technologies_hold_no_script_or_link():
    cards = (DEMO_FOLDER / "inside.html").read_text(encoding="utf-8")

    assert not re.search(r"<script|<a |https?:|\son\w+=", cards)


def test_pictures_are_current_and_hold_no_script_or_link():
    pictures = {"wide": draw_wide_scheme(), "phone": draw_phone_scheme()}
    for layout, picture in pictures.items():
        saved_picture = (DEMO_FOLDER / f"how_it_works_{layout}.svg").read_text(encoding="utf-8")

        assert saved_picture == picture
        assert "<script" not in picture
        assert re.findall(r"https?://[^\"]+", picture) == ["http://www.w3.org/2000/svg"]


def test_hosting_gets_the_same_versions_as_this_repository():
    project = tomllib.loads((REPOSITORY_FOLDER / "pyproject.toml").read_text(encoding="utf-8"))
    known_versions = {*project["dependency-groups"]["demo"], *project["project"]["dependencies"]}
    lines = (DEMO_FOLDER / "requirements.txt").read_text(encoding="utf-8").splitlines()

    assert {line for line in lines if line and not line.startswith("#")} <= known_versions


def test_visitors_never_see_error_details_and_cannot_upload_files():
    settings = tomllib.loads(
        (REPOSITORY_FOLDER / ".streamlit" / "config.toml").read_text(encoding="utf-8")
    )

    assert settings["client"]["showErrorDetails"] == "none"
    assert "file_uploader" not in (DEMO_FOLDER / "page.py").read_text(encoding="utf-8")


def test_first_screen_says_that_it_shows_an_example_with_a_saved_answer():
    app = run_page()

    assert any(text.value.startswith("**Example:**") for text in app.markdown)
    assert any(
        "Claude Opus 5.6, saved on 29 December 2026" in caption.value for caption in app.caption
    )


def test_counter_shows_the_calls_left_and_goes_down_at_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    use_fake_model(monkeypatch, tmp_path)
    app = run_page()
    assert f"Live checks left: {MAX_CALLS_PER_VISIT} of" in read_markdown(app)

    app.button(key="ask-model").click().run()
    assert f"Live checks left: {MAX_CALLS_PER_VISIT - 1} of" in read_markdown(app)

    for _ in range(MAX_CALLS_PER_VISIT - 1):
        app.button(key="ask-model").click().run()
    assert "No live checks left" in read_markdown(app)


def test_counter_shows_the_limit_of_all_visitors_when_it_is_closer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    use_fake_model(monkeypatch, tmp_path)
    limits = page.DAILY_LIMITS
    for _ in range(MAX_CALLS_PER_DAY - 3):
        limits.set_real_price(limits.reserve_call(), 0)

    assert "Live checks left: 3** today, for all visitors" in read_markdown(run_page())


def test_counter_is_hidden_when_the_live_check_is_off():
    assert "ive checks left" not in read_markdown(run_page())
