"""Tests of the JSON Lines files the experiments save their results in."""

import logging
from pathlib import Path

import pytest

from experiments.json_lines import append_json_line, read_json_lines


def test_no_file_means_no_records(tmp_path: Path) -> None:
    assert read_json_lines(tmp_path / "missing.jsonl") == []


def test_records_come_back_in_order_and_unicode_stays_readable(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "records.jsonl"

    append_json_line(path, {"key": "a", "text": "caf\u00e9"})
    append_json_line(path, {"key": "b"})

    assert read_json_lines(path) == [{"key": "a", "text": "caf\u00e9"}, {"key": "b"}]
    assert "caf\u00e9" in path.read_text(encoding="utf-8")


def test_a_cut_last_line_is_skipped_with_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "records.jsonl"
    path.write_text('{"key": "a"}\n\n{"key": "b", "sco', encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        records = read_json_lines(path)

    assert records == [{"key": "a"}]
    assert "line 3 is not whole JSON" in caplog.text


def test_a_line_cut_inside_a_non_ascii_letter_is_skipped(tmp_path: Path) -> None:
    path = tmp_path / "records.jsonl"
    append_json_line(path, {"key": "a", "text": "dash \u2014 kept"})
    hebrew_letter = "\u05e9".encode()
    # Half of a two-byte letter: the file is no longer valid UTF-8 as a whole.
    cut_line = b'{"key": "b", "text": "' + hebrew_letter[:1]
    path.write_bytes(path.read_bytes() + cut_line)

    assert read_json_lines(path) == [{"key": "a", "text": "dash \u2014 kept"}]

    append_json_line(path, {"key": "c"})

    assert read_json_lines(path)[-1] == {"key": "c"}


def test_an_append_after_a_cut_line_starts_a_new_line(tmp_path: Path) -> None:
    path = tmp_path / "records.jsonl"
    path.write_text('{"key": "a"}\n{"key": "b", "sco', encoding="utf-8")

    append_json_line(path, {"key": "c"})

    assert read_json_lines(path) == [{"key": "a"}, {"key": "c"}]
    assert path.read_text(encoding="utf-8").endswith('{"key": "c"}\n')
