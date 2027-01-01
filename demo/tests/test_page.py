"""The page runs from top to bottom without a browser, a key or a network."""

import json
import re
import shutil
import socket
import tomllib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from html import escape
from pathlib import Path
from typing import Any

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from demo import eval_cases, page, saved_examples, saved_prds
from demo.draw_scheme import draw_phone_scheme, draw_readme_scheme, draw_wide_scheme
from demo.eval_cases import load_compared_cases
from demo.eval_numbers import load_newest_numbers
from demo.limits import (
    MAX_CALLS_PER_DAY,
    MAX_CALLS_PER_VISIT,
    MAX_REQUIREMENT_CHARACTERS,
    MAX_REQUIREMENT_COUNT,
    DailyLimits,
    LimitReachedError,
)
from demo.measured_decisions import MEASURED_DECISIONS
from demo.saved_examples import load_example
from demo.saved_prds import load_extraction, read_prd
from prdrift.adapters.llm.factory import ANTHROPIC_API_KEY_VARIABLE
from prdrift.adapters.retrieval.tree_sitter_chunker import DEFINITION_KINDS
from prdrift.application.accounting import JsonLinesLedger
from prdrift.application.llm_client import LLMProviderError, LLMTimeoutError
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
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    error: Exception | None = None,
    extra_behaviour: tuple[str, ...] = (HOSTILE_TEXT,),
) -> FakeLLMClient:
    """Turn the live check on with a model that calls every requirement missing."""
    answer = {
        "statuses": [
            {"req_id": f"REQ-{number:03d}", "status": "MISSING", "reason": HOSTILE_TEXT}
            for number in range(1, 5)
        ],
        "undocumented_behaviour": extra_behaviour,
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


def read_requirement_fields(app: AppTest) -> tuple[str | None, ...]:
    """Return the texts of the requirement fields, from top to bottom."""
    return tuple(
        field.value for field in app.text_area if field.key and field.key.startswith("requirement_")
    )


def get_saved_texts(name: str) -> tuple[str, ...]:
    """Return the texts of the requirements saved for the ready PRD."""
    return tuple(requirement.text for requirement in load_extraction(name).requirements)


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


@pytest.mark.parametrize("name", page.EXAMPLE_ICONS)
def test_every_breakage_fills_the_text_fields(name: str):
    app = run_page()

    app.button(key=f"break-{name}").click().run()

    assert not app.exception
    example = load_example(name)
    assert example.explanation in read_markdown(app)
    assert app.text_area(key="diff_text").value == example.diff
    assert read_requirement_fields(app) == page.get_example_requirements(example)


def test_no_answer_is_shown_before_the_visitor_asks():
    assert "What the model found" not in [item.value for item in run_page().subheader]


def test_live_check_sends_the_edited_texts_and_shows_the_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    client = use_fake_model(monkeypatch, tmp_path)
    app = run_page()
    app.text_area(key="requirement_2").set_value("The discount is never more than 70.")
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


def check_ready_bug(name: str) -> list[str]:
    """Press the button of a ready bug, then the check; return the Markdown texts in order."""
    app = run_page()
    app.button(key=f"break-{name}").click().run()
    app.button(key="ask-model").click().run()
    assert not app.exception
    return [item.value for item in app.markdown]


def find_first(texts: list[str], part: str) -> int:
    """Return the place of the first text after the summary that holds the part."""
    start = next(number for number, text in enumerate(texts) if "requirements done." in text)
    return next(number for number, text in enumerate(texts) if number > start and part in text)


def test_extra_behaviour_stands_above_the_done_requirements():
    texts = check_ready_bug("free-coffee")

    assert "**4 of 4 requirements done. 1 extra behaviour nobody asked for.**" in texts
    assert find_first(texts, "EXTRA BEHAVIOUR") < find_first(texts, "**DONE**")
    assert any("The model is right: we planted this." in text for text in texts)


def test_broken_requirement_stands_above_the_extra_behaviour():
    texts = check_ready_bug("all-at-once")

    assert "**2 of 4 requirements done. 1 extra behaviour nobody asked for.**" in texts
    assert find_first(texts, "**MISSING**") < find_first(texts, "EXTRA BEHAVIOUR")
    assert find_first(texts, "EXTRA BEHAVIOUR") < find_first(texts, "**DONE**")


def test_correct_code_has_no_extra_behaviour():
    texts = check_ready_bug("nothing-broken")

    assert "**4 of 4 requirements done.**" in texts
    assert any("The model is right: nothing extra here." in text for text in texts)
    assert not any("we planted this" in text for text in texts)


def test_missed_extra_behaviour_is_marked_wrong(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    use_fake_model(monkeypatch, tmp_path, extra_behaviour=())

    texts = check_ready_bug("free-coffee")

    assert any("Wrong: the model missed it." in text for text in texts)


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
    for number in range(1, 5):
        app.text_area(key=f"requirement_{number}").set_value(" \n ")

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
    app.text_area(key="requirement_1").set_value(HOSTILE_TEXT)

    app.button(key="ask-model").click().run()

    # The visitor's requirement, the model's reason for each of the four and its extra behaviour.
    shown_texts = [text.value for text in app.text]
    assert sum(HOSTILE_TEXT in text for text in shown_texts) == 1 + 4 + 1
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


def find_case_table(app: AppTest) -> str:
    """Return the HTML of the table "Case by case"."""
    return next(item.proto.body for item in app.get("html") if '"prdrift-cases"' in item.proto.body)


def copy_reports(folder: Path) -> None:
    """Copy the committed eval reports, so a test can break one of them."""
    shutil.copytree(eval_cases.REPORTS_FOLDER, folder, dirs_exist_ok=True)


def test_details_of_the_evals_are_folded():
    expanders = {expander.label: expander for expander in run_page().expander}

    for label in (
        "Case by case: which model failed where",
        "Decisions made by measuring: search, code size, reranker",
    ):
        assert not expanders[label].proto.expanded


def test_case_table_shows_every_case_and_model():
    table = find_case_table(run_page())

    assert table.count("<details>") == 21
    assert table.count('class="prdrift-mark ') == 21 * 6
    assert table.count("no answer</b>") == 4


def test_model_with_a_broken_file_leaves_only_the_case_table(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    copy_reports(tmp_path)
    broken_path = next(tmp_path.glob("*glm*.csv"))
    broken_path.write_text("half a fi", encoding="utf-8")
    monkeypatch.setattr(
        page, "load_compared_cases", partial(load_compared_cases, reports_folder=tmp_path)
    )

    app = run_page()

    assert "GLM" not in find_case_table(app)
    assert "Cannot be shown now: GLM-4.7 Flash." in read_markdown(app)
    cards = next(
        str(item.proto) for item in app.get("html") if "Extra behaviour" in str(item.proto)
    )
    assert "GLM-4.7 Flash" in cards


def test_page_without_any_case_file_still_shows_the_cards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setattr(
        page, "load_compared_cases", partial(load_compared_cases, reports_folder=tmp_path)
    )

    app = run_page()

    assert [warning.value for warning in app.warning] == ["The table of cases cannot be shown now."]
    assert any("Best value for money" in str(item.proto) for item in app.get("html"))


def test_first_screen_links_to_the_repository():
    bodies = [item.proto.body for item in run_page().get("html")]

    assert any(f'href="{page.REPOSITORY_URL}"' in body for body in bodies)


def test_page_icon_is_our_own_file(monkeypatch: pytest.MonkeyPatch):
    icons = []
    set_page_config = st.set_page_config

    def remember_icon(*, page_icon: Any, **settings: Any) -> None:
        icons.append(page_icon)
        set_page_config(page_icon=page_icon, **settings)

    monkeypatch.setattr(st, "set_page_config", remember_icon)

    run_page()

    # An icon by name, such as ":material/rule:", would come from a server of Google.
    assert icons == [DEMO_FOLDER / "page_icon.svg"]
    assert icons[0].is_file()


def test_measured_decisions_name_their_conditions_and_sources():
    cards = next(item.proto.body for item in run_page().get("html") if "Source:" in item.proto.body)

    for decision in MEASURED_DECISIONS:
        assert escape(decision.title) in cards
        assert escape(decision.conditions) in cards
        assert ", ".join(decision.sources) in cards


def test_changed_line_is_shown_first_and_goes_to_a_person():
    app = run_page()

    assert app.segmented_control(key="claimed_proof").value == "Changed"
    assert "discount = min(total * 0.10, 50)" in [code.value for code in app.code]
    assert "The code has no such line." in read_markdown(app)
    assert "**NEEDS DECISION**" in read_markdown(app)


def test_real_proof_keeps_the_status_done():
    app = run_page()

    app.segmented_control(key="claimed_proof").set_value("Real").run()

    assert not app.exception
    assert "so the answer stays" in read_markdown(app)
    assert "**NEEDS DECISION**" not in read_markdown(app)


def test_hebrew_requirement_is_checked_and_shown_as_it_is(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    client = use_fake_model(monkeypatch, tmp_path)
    app = run_page()
    app.text_area(key="requirement_1").set_value(HEBREW_RULE)

    app.button(key="ask-model").click().run()

    assert HEBREW_RULE in client.prompts[0]
    assert HEBREW_RULE in [text.value for text in app.text]


def test_added_requirement_is_checked_and_gets_its_own_status(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    client = use_fake_model(monkeypatch, tmp_path)
    app = run_page()
    app.button(key="add-requirement").click().run()
    app.text_area(key="requirement_5").set_value("Shipping is\nfree.")

    app.button(key="ask-model").click().run()

    assert not app.exception
    # One field is one requirement, also when the visitor breaks its line.
    assert "REQ-005: Shipping is free." in client.prompts[0]
    assert "Shipping is free." in [text.value for text in app.text]


def test_empty_field_is_not_checked(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = use_fake_model(monkeypatch, tmp_path)
    app = run_page()
    app.text_area(key="requirement_1").set_value("")

    app.button(key="ask-model").click().run()

    assert not app.exception
    assert "REQ-003" in client.prompts[0]
    assert "REQ-004:" not in client.prompts[0]


def test_planted_bug_keeps_the_requirements_of_the_visitor():
    app = run_page()
    app.text_area(key="requirement_1").set_value("My own rule.").run()

    app.button(key="break-no-cap").click().run()

    assert app.text_area(key="requirement_1").value == "My own rule."
    assert app.text_area(key="diff_text").value == load_example("no-cap").diff


def test_removed_field_comes_back_empty():
    app = run_page()
    app.button(key="add-requirement").click().run()
    app.text_area(key="requirement_5").set_value("My own rule.").run()
    app.segmented_control(key="prd_language").set_value(page.HEBREW).run()
    assert len(read_requirement_fields(app)) == 4

    app.button(key="add-requirement").click().run()

    assert app.text_area(key="requirement_5").value == ""


def test_no_field_can_be_added_over_the_limit():
    app = run_page()
    for _ in range(MAX_REQUIREMENT_COUNT - 4):
        app.button(key="add-requirement").click().run()

    assert len(read_requirement_fields(app)) == MAX_REQUIREMENT_COUNT
    assert app.button(key="add-requirement").disabled


def test_language_switch_changes_the_prd_and_its_requirements_but_not_the_code():
    app = run_page()
    app.text_area(key="diff_text").set_value("+my own line")

    app.segmented_control(key="prd_language").set_value(page.HEBREW).run()

    assert app.text_area(key="prd_text").value == read_prd("hebrew")
    assert read_requirement_fields(app) == get_saved_texts("hebrew")
    assert app.text_area(key="diff_text").value == "+my own line"
    # The requirement is in English, the proof under it is in the words of the PRD.
    quotes = [f'"{item.quote}"' for item in load_extraction("hebrew").requirements]
    assert set(quotes) <= {text.value for text in app.text}

    app.segmented_control(key="prd_language").set_value(page.ENGLISH).run()
    assert read_requirement_fields(app) == get_saved_texts("english")


def use_fake_extractor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, quotes_by_text: dict[str, str]
) -> FakeLLMClient:
    """Turn the live model on with one that extracts these requirements."""
    client = use_fake_model(monkeypatch, tmp_path)
    requirements = [
        {"text": text, "quote": quote, "category": "functional"}
        for text, quote in quotes_by_text.items()
    ]
    client.answer_text = json.dumps({"requirements": requirements})
    return client


def test_extraction_reads_the_edited_prd_and_fills_the_fields(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    client = use_fake_extractor(monkeypatch, tmp_path, {"Tea is free.": "tea costs nothing"})
    app = run_page()
    app.text_area(key="prd_text").set_value("People like tea, so tea costs nothing.")

    app.button(key="extract").click().run()

    assert not app.exception
    [prompt] = client.prompts
    assert "so tea costs nothing" in prompt
    assert read_requirement_fields(app) == ("Tea is free.",)
    assert '"tea costs nothing"' in [text.value for text in app.text]
    assert f"Live checks left: {MAX_CALLS_PER_VISIT - 1} of" in read_markdown(app)


def test_quote_is_hidden_after_the_visitor_changes_the_requirement():
    app = run_page()
    quote = f'"{load_extraction("english").requirements[1].quote}"'
    assert quote in [text.value for text in app.text]

    app.text_area(key="requirement_2").set_value("The discount is never more than 70.").run()

    assert quote not in [text.value for text in app.text]


def test_requirement_without_real_words_of_the_prd_is_left_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    use_fake_extractor(monkeypatch, tmp_path, {"Real.": "tea", "Invented.": "coffee"})
    app = run_page()
    app.text_area(key="prd_text").set_value("Only tea.")

    app.button(key="extract").click().run()

    assert read_requirement_fields(app) == ("Real.",)
    assert "1 left out: no such words in the PRD" in read_markdown(app)


def test_only_invented_requirements_are_named_and_not_shown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    use_fake_extractor(monkeypatch, tmp_path, {"Invented.": "coffee", "Also.": "milk"})
    app = run_page()
    app.text_area(key="prd_text").set_value("Only tea.")

    app.button(key="extract").click().run()

    assert "Requirements left out: 2." in app.warning[0].value
    assert read_requirement_fields(app) == get_saved_texts("english")


def test_requirement_too_long_for_a_field_is_left_out_whole(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    longest = "x" * MAX_REQUIREMENT_CHARACTERS
    quotes_by_text = {longest + "x": "tea", longest: "tea", "Tea is hot.": "tea"}
    use_fake_extractor(monkeypatch, tmp_path, quotes_by_text)
    app = run_page()
    app.text_area(key="prd_text").set_value("Only tea.")

    app.button(key="extract").click().run()

    assert read_requirement_fields(app) == (longest, "Tea is hot.")
    assert "1 more do not fit on this page" in read_markdown(app)


def test_vague_requirement_shows_why_it_is_unclear(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = use_fake_model(monkeypatch, tmp_path)
    requirement = {"text": "Tea is nice.", "quote": "tea", "category": "ui", "ambiguous": True}
    requirement["ambiguity_reason"] = HOSTILE_TEXT
    client.answer_text = json.dumps({"requirements": [requirement]})
    app = run_page()
    app.text_area(key="prd_text").set_value("Only tea.")

    app.button(key="extract").click().run()

    assert f"Unclear: {HOSTILE_TEXT}" in [text.value for text in app.text]


def test_changed_prd_warns_that_the_requirements_are_old():
    app = run_page()
    assert not app.warning

    app.text_area(key="prd_text").set_value("Tea is free.").run()
    assert "from an earlier text of the PRD" in app.warning[0].value

    app.text_area(key="prd_text").set_value(read_prd("english")).run()
    assert not app.warning


@pytest.mark.parametrize("button", ["extract", "ask-model"])
def test_paid_answer_survives_a_change_during_the_call(
    button: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    client = use_fake_model(monkeypatch, tmp_path)
    if button == "extract":
        client = use_fake_extractor(monkeypatch, tmp_path, {"Tea is free.": "Orders"})
    app = run_page()

    @contextmanager
    def stop_after_the_call(text: str) -> Iterator[None]:
        # Streamlit stops the script here when the visitor has changed something meanwhile.
        yield
        st.stop()

    monkeypatch.setattr(st, "spinner", stop_after_the_call)
    app.button(key=button).click().run()
    app.run()

    assert len(client.prompts) == 1
    if button == "extract":
        assert read_requirement_fields(app) == ("Tea is free.",)
    else:
        assert "What the model found" in [item.value for item in app.subheader]


def test_change_during_a_call_waits_for_its_answer():
    # A test runs one script at a time, so it can only see that the setting is there.
    settings = tomllib.loads(
        (REPOSITORY_FOLDER / ".streamlit" / "config.toml").read_text(encoding="utf-8")
    )

    assert settings["runner"]["fastReruns"] is False


def test_broken_ready_prd_hides_only_its_language(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    shutil.copytree(saved_prds.PRDS_FOLDER, tmp_path / "prds")
    (tmp_path / "prds" / "hebrew.json").write_text("{", encoding="utf-8")
    monkeypatch.setattr(saved_prds, "PRDS_FOLDER", tmp_path / "prds")

    app = run_page()

    assert [warning.value for warning in app.warning] == ["A ready PRD cannot be shown now."]
    assert app.segmented_control(key="prd_language").options == [page.ENGLISH]
    assert read_requirement_fields(app) == get_saved_texts("english")


def test_page_without_ready_prds_still_shows_the_evals(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setattr(saved_prds, "PRDS_FOLDER", tmp_path)

    app = run_page()

    assert any(header.value.startswith("Evals") for header in app.header)


def test_visitor_is_told_not_to_paste_confidential_text():
    app = run_page()

    assert any("confidential" in caption.value for caption in app.caption)


def test_nothing_is_said_about_hidden_requirements_when_all_are_shown():
    app = run_page()

    assert "left out" not in read_markdown(app)
    assert "do not fit on this page" not in read_markdown(app)


def test_requirements_over_the_limit_are_named(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    quotes_by_text = {f"Rule {number}.": "tea" for number in range(MAX_REQUIREMENT_COUNT + 2)}
    use_fake_extractor(monkeypatch, tmp_path, quotes_by_text)
    app = run_page()
    app.text_area(key="prd_text").set_value("Only tea.")

    app.button(key="extract").click().run()

    assert len(read_requirement_fields(app)) == MAX_REQUIREMENT_COUNT
    assert "2 more do not fit on this page" in read_markdown(app)


def test_prd_without_requirements_keeps_the_fields(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    use_fake_extractor(monkeypatch, tmp_path, {})
    app = run_page()
    app.text_area(key="prd_text").set_value("We like tea.")

    app.button(key="extract").click().run()

    assert "found no requirement" in app.warning[0].value
    assert read_requirement_fields(app) == get_saved_texts("english")


def test_empty_prd_is_refused_before_a_call(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = use_fake_extractor(monkeypatch, tmp_path, {})
    app = run_page()
    app.text_area(key="prd_text").set_value(" ")

    app.button(key="extract").click().run()

    assert app.warning[0].value == "The PRD is empty."
    assert client.prompts == []


def test_ready_prd_gets_its_saved_requirements_when_the_live_check_is_off():
    app = run_page()
    app.text_area(key="requirement_1").set_value("My own rule.").run()

    app.button(key="extract").click().run()

    assert "These are the saved requirements." in app.warning[0].value
    assert read_requirement_fields(app) == get_saved_texts("english")


def test_own_prd_keeps_the_fields_when_the_live_check_is_off():
    app = run_page()
    app.text_area(key="prd_text").set_value("Tea is free.")

    app.button(key="extract").click().run()

    assert app.warning[0].value == "The live check is off on this server."
    assert read_requirement_fields(app) == get_saved_texts("english")


def test_every_button_is_off_while_the_model_reads_the_prd(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(page, "extract_from_prd", lambda *arguments: st.stop())
    app = run_page()

    app.button(key="extract").click().run()

    assert all(button.disabled for button in app.button)
    assert app.segmented_control(key="prd_language").disabled
    # A field that is switched off would lose the edit made right before the click.
    assert not any(field.disabled for field in app.text_area)


def test_extracted_text_is_never_markdown_or_html(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    use_fake_extractor(monkeypatch, tmp_path, {HOSTILE_TEXT: HOSTILE_TEXT})
    app = run_page()
    app.text_area(key="prd_text").set_value(HOSTILE_TEXT)

    app.button(key="extract").click().run()

    assert read_requirement_fields(app) == (HOSTILE_TEXT,)
    assert f'"{HOSTILE_TEXT}"' in [text.value for text in app.text]
    assert "evil.example" not in read_markdown(app)
    assert all("evil.example" not in str(item.proto) for item in app.get("html"))


def test_wrong_answers_about_a_hebrew_ready_bug_are_marked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    use_fake_model(monkeypatch, tmp_path)
    app = run_page()
    app.segmented_control(key="prd_language").set_value(page.HEBREW).run()

    app.button(key="ask-model").click().run()

    assert read_markdown(app).count("Wrong answer.") == 4


def test_hebrew_ready_bug_gets_no_english_saved_answer():
    app = run_page()
    app.segmented_control(key="prd_language").set_value(page.HEBREW).run()

    app.button(key="ask-model").click().run()

    assert page.SAVED_ANSWER_HINT in app.warning[0].value
    assert not app.info


def test_steps_of_the_hint_bring_a_saved_answer_back():
    app = run_page()
    app.text_area(key="prd_text").set_value("My own PRD.")
    app.text_area(key="requirement_1").set_value("My own rule.")
    app.text_area(key="diff_text").set_value("+my own line")
    app.button(key="ask-model").click().run()
    assert page.SAVED_ANSWER_HINT in app.warning[-1].value

    app.segmented_control(key="prd_language").set_value(page.HEBREW).run()
    app.segmented_control(key="prd_language").set_value(page.ENGLISH).run()
    app.button(key="break-no-cap").click().run()
    app.button(key="ask-model").click().run()

    assert not app.warning
    assert "This is a saved answer" in app.info[0].value


def test_requirement_from_an_own_prd_is_checked_against_a_planted_bug(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    client = use_fake_extractor(
        monkeypatch, tmp_path, {"Tea is free.": "tea costs nothing", "Invented.": "coffee"}
    )
    app = run_page()
    app.text_area(key="prd_text").set_value("People like tea, so tea costs nothing.")
    app.button(key="extract").click().run()
    app.button(key="break-no-cap").click().run()
    # DONE without a line of the code as its proof.
    status = {"req_id": "REQ-001", "status": "DONE", "reason": "It is there."}
    client.answer_text = json.dumps({"statuses": [status], "undocumented_behaviour": []})

    app.button(key="ask-model").click().run()

    assert not app.exception
    _, check_prompt = client.prompts
    assert "Tea is free." in check_prompt
    assert "Invented." not in check_prompt
    # The whole text of the card: the other blocks add the meaning of the status after it.
    assert page.format_status("NEEDS_DECISION") in [item.value for item in app.markdown]
    assert f"Live checks left: {MAX_CALLS_PER_VISIT - 2} of" in read_markdown(app)


def test_answer_does_not_move_the_blocks_under_it():
    # Streamlit closes an open table when its place on the page changes.
    app = run_page()
    block_count = len(app.main.children)

    app.button(key="ask-model").click().run()

    assert "What the model found" in [item.value for item in app.subheader]
    assert len(app.main.children) == block_count


def test_only_the_code_field_keeps_one_direction():
    # A browser draws the direction, so the test can only see that the rule is there.
    style = (DEMO_FOLDER / "style.css").read_text(encoding="utf-8")
    selectors = "".join(re.findall(r"([^{}]+)\{\s*unicode-bidi: plaintext", style))

    assert '[class*="st-key-requirement_"] textarea' in selectors
    assert '[data-testid="stText"]' in selectors
    assert ".st-key-prd_text textarea" in selectors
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
    pictures = {
        "wide": draw_wide_scheme(),
        "phone": draw_phone_scheme(),
        "readme": draw_readme_scheme(),
    }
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


def test_counter_promises_no_checks_after_the_provider_refused_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    client = use_fake_model(monkeypatch, tmp_path, LLMProviderError("spending limit", 400))
    app = run_page()

    app.button(key="ask-model").click().run()

    assert "The live check is not available now." in app.info[0].value
    assert "HTTP" not in app.info[0].value
    assert "The live check is not available now." in read_markdown(app)
    assert "ive checks left" not in read_markdown(app)

    # The limit is raised or a new month starts: the next click works and the number is back.
    client.error = None
    app.button(key="ask-model").click().run()

    assert "Live answer" in read_markdown(app)
    assert f"Live checks left: {MAX_CALLS_PER_VISIT - 2} of" in read_markdown(app)


def test_counter_is_hidden_when_the_live_check_is_off():
    assert "ive checks left" not in read_markdown(run_page())
