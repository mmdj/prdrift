import logging

import pytest

from prdrift.adapters.storage.local_files import (
    find_snapshot_by_source_hash,
    get_requirements_path,
    get_snapshot_dir,
    load_requirements,
    save_requirements,
    save_snapshot,
)
from prdrift.domain.models import Snapshot
from tests.fakes import make_requirement

CACHE_KEY = ("v5", "ollama", "gemma4:cloud")


def make_snapshot(source_hash: str = "a" * 64, content_hash: str = "b" * 64) -> Snapshot:
    return Snapshot(
        source_kind="markdown",
        source_name="prd.md",
        source_hash=source_hash,
        content_hash=content_hash,
        markdown="# Discounts\n",
        anchors=(),
        comments=(),
    )


def test_saved_snapshot_is_found_and_leaves_no_temporary_file(tmp_path):
    snapshot = make_snapshot()

    save_snapshot(snapshot, tmp_path)

    assert find_snapshot_by_source_hash(snapshot.source_hash, tmp_path) == snapshot
    assert list(tmp_path.rglob("*.tmp")) == []


def test_damaged_snapshot_file_is_skipped_with_a_warning(tmp_path, caplog):
    snapshot = make_snapshot()
    save_snapshot(snapshot, tmp_path)
    # A file cut in the middle of writing, from another document. "0..." sorts before "b...",
    # so the search reads the damaged file first.
    damaged_dir = get_snapshot_dir("0" * 64, tmp_path)
    damaged_dir.mkdir(parents=True)
    (damaged_dir / "snapshot.json").write_text('{"source_kind": "docx", "sour', encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        found = find_snapshot_by_source_hash(snapshot.source_hash, tmp_path)

    assert found == snapshot
    assert "skipped a damaged snapshot file" in caplog.text


def test_saved_requirements_are_loaded_back(tmp_path):
    requirements = [make_requirement(quote="Orders of 100 or more get a 10% discount.")]

    save_requirements("b" * 64, *CACHE_KEY, requirements, tmp_path)

    assert load_requirements("b" * 64, *CACHE_KEY, tmp_path) == requirements
    assert list(tmp_path.rglob("*.tmp")) == []


def test_damaged_requirements_file_names_the_file_instead_of_blaming_the_model(tmp_path):
    requirements_path = get_requirements_path("b" * 64, *CACHE_KEY, tmp_path)
    requirements_path.parent.mkdir(parents=True)
    requirements_path.write_text('[{"req_id": "REQ-001", "te', encoding="utf-8")

    with pytest.raises(ValueError, match="Stored requirements file is damaged") as error_info:
        load_requirements("b" * 64, *CACHE_KEY, tmp_path)

    assert str(requirements_path) in str(error_info.value)
