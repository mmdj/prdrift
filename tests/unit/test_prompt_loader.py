from pathlib import Path

import pytest

from prdrift.application.extract_requirements import PROMPT_VERSION
from prdrift.application.prompt_loader import load_prompt


def test_prompt_is_read_from_the_given_folder(tmp_path: Path):
    # tmp_path is an empty temporary folder that pytest creates for this test only.
    prompt_folder = tmp_path / "greet"
    prompt_folder.mkdir()
    (prompt_folder / "v1.md").write_text("Say hello to {name}.", encoding="utf-8")

    assert load_prompt("greet", "v1", prompts_dir=tmp_path) == "Say hello to {name}."


def test_missing_version_raises_file_not_found(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        load_prompt("greet", "v9", prompts_dir=tmp_path)


def test_real_extraction_prompt_has_document_placeholder():
    # Default folder: the repo's prompts/. The code replaces "{document}" in the version it uses,
    # so it must exist there.
    assert "{document}" in load_prompt("extract_requirements", PROMPT_VERSION)
