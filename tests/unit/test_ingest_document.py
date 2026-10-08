from pathlib import Path

import pytest

from prdrift.application.ingest_document import ingest_document
from prdrift.domain.models import Requirement

PRD_TEXT = "# Discounts\n\n- Orders of 100 or more get a 10% discount.\n"


class FakeExtract:
    """Stands in for extract_requirements: returns one requirement and counts its calls."""

    def __init__(self) -> None:
        self.call_count = 0

    def __call__(self, markdown: str, model: str, prompt_version: str) -> list[Requirement]:
        self.call_count += 1
        return [
            Requirement(
                req_id="REQ-001",
                text="Orders of 100 or more get 10% off.",
                quote="Orders of 100 or more get a 10% discount.",
                category="functional",
            ),
            Requirement(
                req_id="REQ-002",
                text="Staff get no discount.",
                quote="Staff never get the discount.",  # not in the PRD
                category="functional",
            ),
        ]


def write_prd(tmp_path: Path, text: str = PRD_TEXT) -> Path:
    path = tmp_path / "prd.md"
    path.write_text(text, encoding="utf-8")
    return path


def ingest(path: Path, fake_extract: FakeExtract, data_dir: Path, prompt_version: str = "v1"):
    return ingest_document(
        path,
        extract=fake_extract,
        model="gemma4:cloud",
        prompt_version=prompt_version,
        data_dir=data_dir,
    )


def test_second_ingest_reuses_everything(tmp_path):
    path = write_prd(tmp_path)
    data_dir = tmp_path / "data"
    fake_extract = FakeExtract()

    first = ingest(path, fake_extract, data_dir)
    second = ingest(path, fake_extract, data_dir)

    assert fake_extract.call_count == 1
    assert not first.reused_snapshot
    assert not first.reused_requirements
    assert second.reused_snapshot
    assert second.reused_requirements
    assert second.requirements == first.requirements


def test_requirements_file_name_is_safe(tmp_path):
    path = write_prd(tmp_path)
    data_dir = tmp_path / "data"
    result = ingest(path, FakeExtract(), data_dir)

    snapshot_dir = data_dir / "snapshots" / result.snapshot.content_hash
    assert (snapshot_dir / "snapshot.json").is_file()
    assert (snapshot_dir / "snapshot.md").read_text(encoding="utf-8") == PRD_TEXT
    assert (snapshot_dir / "requirements" / "v1__gemma4-cloud.json").is_file()


def test_anchor_ids_and_ungrounded_ids_are_filled(tmp_path):
    path = write_prd(tmp_path)
    data_dir = tmp_path / "data"
    fake_extract = FakeExtract()

    first = ingest(path, fake_extract, data_dir)
    second = ingest(path, fake_extract, data_dir)

    # Line 3 is the list item, the second non-empty line: anchor p-0001.
    assert [requirement.anchor_id for requirement in first.requirements] == ["p-0001", None]
    assert first.ungrounded_ids == ["REQ-002"]
    # The anchors are saved with the requirements and come back on reuse.
    assert [requirement.anchor_id for requirement in second.requirements] == ["p-0001", None]
    assert second.ungrounded_ids == ["REQ-002"]


def test_changed_word_gives_new_extraction(tmp_path):
    path = write_prd(tmp_path)
    data_dir = tmp_path / "data"
    fake_extract = FakeExtract()

    first = ingest(path, fake_extract, data_dir)
    write_prd(tmp_path, PRD_TEXT.replace("10%", "15%"))
    second = ingest(path, fake_extract, data_dir)

    assert fake_extract.call_count == 2
    assert not second.reused_snapshot
    assert not second.reused_requirements
    assert second.snapshot.content_hash != first.snapshot.content_hash


def test_new_prompt_version_gives_new_extraction(tmp_path):
    path = write_prd(tmp_path)
    data_dir = tmp_path / "data"
    fake_extract = FakeExtract()

    ingest(path, fake_extract, data_dir, prompt_version="v1")
    second = ingest(path, fake_extract, data_dir, prompt_version="v2")

    assert fake_extract.call_count == 2
    # The text did not change, so the snapshot is still reused.
    assert second.reused_snapshot
    assert not second.reused_requirements


def test_unsupported_suffix_raises(tmp_path):
    path = tmp_path / "prd.txt"
    path.write_text(PRD_TEXT, encoding="utf-8")
    fake_extract = FakeExtract()

    with pytest.raises(ValueError, match=r"\.docx, \.md"):
        ingest(path, fake_extract, tmp_path / "data")
    assert fake_extract.call_count == 0
