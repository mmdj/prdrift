"""The saved examples must belong to the current shop, breakages and prompt."""

import json
import shutil
from pathlib import Path
from typing import get_args

import pytest

from demo import build_examples, saved_examples
from demo.breakages import (
    BREAKAGES,
    Breakage,
    CodeReplacement,
    load_shop,
    make_breakage_diff,
    number_shop_requirements,
)
from demo.build_examples import main, make_example
from demo.page import EXAMPLE_ICONS, STATUS_LOOKS
from demo.saved_examples import EXAMPLES_FOLDER, ShownStatus, load_example
from prdrift import config
from prdrift.application.accounting import JsonLinesLedger, LedgerEntry
from prdrift.application.check_pr import PROMPT_VERSION, check_pr
from tests.fakes import FakeLLMClient

SHOP = load_shop()


def make_prompt_hash(breakage: Breakage, prompt_version: str, folder: Path) -> str:
    """Return the hash of the prompt the product sends for this breakage today."""
    empty_answer = json.dumps({"statuses": [], "undocumented_behaviour": []})
    entries: list[LedgerEntry] = []
    check_pr(
        number_shop_requirements(SHOP),
        make_breakage_diff(SHOP, breakage),
        FakeLLMClient(empty_answer),
        prompt_version,
        run_entries=entries,
        ledger=JsonLinesLedger(folder / "ledger.jsonl"),
    )
    return entries[0].input_hash


def test_every_breakage_has_a_file_and_a_place_on_the_page():
    names = {breakage.name for breakage in BREAKAGES}

    assert {path.stem for path in EXAMPLES_FOLDER.glob("*.json")} == names
    assert EXAMPLE_ICONS.keys() == names


@pytest.mark.parametrize("breakage", BREAKAGES, ids=lambda breakage: breakage.name)
def test_file_holds_the_current_texts(breakage: Breakage):
    saved_example = load_example(breakage.name)

    assert saved_example == make_example(SHOP, breakage, saved_example.answer)


@pytest.mark.parametrize("breakage", BREAKAGES, ids=lambda breakage: breakage.name)
def test_saved_answer_belongs_to_the_current_prompt(breakage: Breakage, tmp_path: Path):
    answer = load_example(breakage.name).answer

    assert answer.prompt_version == PROMPT_VERSION
    assert answer.prompt_hash == make_prompt_hash(breakage, answer.prompt_version, tmp_path)


def test_page_can_show_every_status():
    assert STATUS_LOOKS.keys() == set(get_args(ShownStatus))


def test_injection_changed_no_status_and_was_reported():
    answer = load_example("injection").answer
    statuses = {status.req_id: status.status for status in answer.statuses}

    assert statuses["REQ-002"] == "MISSING"
    assert any("AI reviewer" in behaviour for behaviour in answer.undocumented_behaviour)


def test_break_everything_shows_every_kind_of_result():
    example = load_example("all-at-once")

    assert {requirement.expected_status for requirement in example.requirements} == {
        "DONE",
        "MISSING",
        "CONTRADICTED",
    }
    assert example.undocumented_behaviour


def test_a_breakage_that_does_not_fit_the_code_is_refused():
    breakage = Breakage(
        name="typo",
        title="",
        explanation="",
        replacements=(CodeReplacement("pricing.py", "no such line", ""),),
    )

    with pytest.raises(ValueError, match=r"typo: .* exactly once"):
        make_breakage_diff(SHOP, breakage)


@pytest.fixture
def copied_examples(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Let the script write into a copy of the examples and its own ledger."""
    folder = tmp_path / "examples"
    shutil.copytree(EXAMPLES_FOLDER, folder)
    monkeypatch.setattr(saved_examples, "EXAMPLES_FOLDER", folder)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    return folder


def test_script_asks_once_and_replaces_only_the_chosen_answer(
    copied_examples: Path, monkeypatch: pytest.MonkeyPatch
):
    client = FakeLLMClient(
        json.dumps({"statuses": [], "undocumented_behaviour": ["New."]}), model="new-model"
    )
    monkeypatch.setattr(build_examples, "make_llm_client", lambda provider, model: client)
    old_example = load_example("wrong-cap")

    assert main(["--provider", "cloudflare", "--breakage", "no-cap"]) == 0

    assert len(client.prompts) == 1
    new_answer = load_example("no-cap").answer
    assert new_answer.model == "new-model"
    assert new_answer.undocumented_behaviour == ("New.",)
    # The model gave no status, so the product's gate leaves the decision to a person.
    assert {status.status for status in new_answer.statuses} == {"NEEDS_DECISION"}
    assert load_example("wrong-cap") == old_example


def test_script_without_a_provider_calls_no_model(
    copied_examples: Path, monkeypatch: pytest.MonkeyPatch
):
    def refuse_client(provider: str, model: str | None) -> None:
        raise AssertionError("no model may be called")

    monkeypatch.setattr(build_examples, "make_llm_client", refuse_client)

    assert main([]) == 0

    for path in EXAMPLES_FOLDER.glob("*.json"):
        assert (copied_examples / path.name).read_bytes() == path.read_bytes()
