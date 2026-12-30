"""The saved requirements must belong to the current PRDs, prompt and shop."""

import json
import re
from pathlib import Path

import pytest

from demo import build_prds
from demo.breakages import load_shop
from demo.saved_prds import PRDS_FOLDER, load_extraction, read_prd
from prdrift.application.accounting import JsonLinesLedger, LedgerEntry
from prdrift.application.extract_requirements import extract_requirements
from prdrift.domain.grounding import is_quote_in_source
from tests.fakes import FakeLLMClient

NAMES = [path.stem for path in PRDS_FOLDER.glob("*.md")]
SHOP_TEXTS = [requirement.text for requirement in load_shop().description.requirements]


@pytest.mark.parametrize("name", NAMES)
def test_saved_requirements_belong_to_the_current_prd_and_prompt(name: str, tmp_path: Path):
    entries: list[LedgerEntry] = []
    client = FakeLLMClient(json.dumps({"requirements": []}))
    extract_requirements(
        read_prd(name), client, run_entries=entries, ledger=JsonLinesLedger(tmp_path / "l.jsonl")
    )

    extraction = load_extraction(name)

    assert extraction.prompt_hash == entries[0].input_hash
    assert all(is_quote_in_source(item.quote, read_prd(name)) for item in extraction.requirements)


def test_english_requirements_are_those_of_the_shop():
    # The saved answers of the breakages are about these texts, word for word.
    assert [item.text for item in load_extraction("english").requirements] == SHOP_TEXTS


@pytest.mark.parametrize("name", NAMES)
def test_every_prd_has_the_requirements_of_the_shop_in_the_same_order(name: str):
    texts = [item.text for item in load_extraction(name).requirements]

    # The numbers are enough to compare: 100 and 10, 50, 100, none.
    assert [sorted(re.findall(r"\d+", text)) for text in texts] == [
        sorted(re.findall(r"\d+", text)) for text in SHOP_TEXTS
    ]


def test_script_writes_one_answer_for_every_prd(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    (tmp_path / "tea.md").write_text("Tea is free.", encoding="utf-8")
    answer = {"requirements": [{"text": "Tea is free.", "quote": "Tea is free", "category": "ui"}]}
    client = FakeLLMClient(json.dumps(answer))
    monkeypatch.setattr("demo.saved_prds.PRDS_FOLDER", tmp_path)
    monkeypatch.setattr(build_prds, "PRDS_FOLDER", tmp_path)
    monkeypatch.setattr(build_prds, "make_live_client", lambda: client)
    monkeypatch.setattr(build_prds, "make_live_ledger", lambda: JsonLinesLedger(tmp_path / "l"))

    build_prds.main()

    assert load_extraction("tea").requirements[0].quote == "Tea is free"
    assert len(client.prompts) == 1
