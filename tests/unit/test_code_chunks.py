"""Tests for the code chunk rules that need no parser: windows of lines and cutting long chunks."""

from itertools import pairwise

import pytest

from prdrift.domain.code_chunks import (
    CodeChunk,
    has_code_text,
    split_into_line_windows,
    split_into_lines,
    split_long_chunk,
    split_long_chunks,
)


def make_numbered_text(line_count: int) -> str:
    return "\n".join(f"line_{number}" for number in range(1, line_count + 1)) + "\n"


def make_chunk(text: str, start_line: int = 1) -> CodeChunk:
    return CodeChunk(
        path="src/billing.py",
        symbol_name="Invoice.total",
        kind="method",
        start_line=start_line,
        end_line=start_line + len(text.split("\n")) - 1,
        text=text,
    )


def test_windows_of_an_empty_file_are_none():
    assert split_into_line_windows("empty.txt", "") == []


def test_windows_of_blank_lines_are_none():
    assert split_into_line_windows("blank.txt", "\n   \n\t\n") == []


def test_windows_overlap_and_reach_the_last_line():
    windows = split_into_line_windows("notes.txt", make_numbered_text(130), 60, 10)

    assert [(window.start_line, window.end_line) for window in windows] == [
        (1, 60),
        (51, 110),
        (101, 130),
    ]
    assert all(window.kind == "window" and window.symbol_name is None for window in windows)
    assert windows[1].text.split("\n")[0] == "line_51"
    assert windows[-1].text.split("\n")[-1] == "line_130"


def test_a_short_file_is_one_window_without_the_empty_line_after_the_last_line_end():
    windows = split_into_line_windows("script.rb", "puts 1\nputs 2\n")

    assert len(windows) == 1
    assert (windows[0].start_line, windows[0].end_line) == (1, 2)
    assert windows[0].text == "puts 1\nputs 2"


def test_a_window_does_not_start_or_end_with_blank_lines():
    windows = split_into_line_windows("script.rb", "\n\nputs 1\n\n", 60, 10)

    assert (windows[0].start_line, windows[0].end_line) == (3, 3)


@pytest.mark.parametrize(("window_lines", "overlap_lines"), [(0, 0), (10, 10), (10, -1)])
def test_windows_refuse_a_bad_size(window_lines, overlap_lines):
    with pytest.raises(ValueError):
        split_into_line_windows("notes.txt", "text", window_lines, overlap_lines)


def test_windows_line_ends_are_plain():
    windows = split_into_line_windows("notes.txt", "first\r\nsecond\r\n")

    assert windows[0].text == "first\nsecond"


def test_only_a_plain_line_end_starts_a_new_line():
    # A form feed or a lone carriage return is not a line end for git, so not for chunks either.
    assert split_into_lines("a\fb\rc\r\nd") == ["a\fb\rc", "d"]


def test_code_text_needs_a_letter_or_a_digit():
    assert not has_code_text("  }\n  );\n")
    assert has_code_text("}\n0")


def test_a_short_chunk_is_not_cut():
    chunk = make_chunk("def total(self):\n    return 1")

    assert split_long_chunk(chunk, 100) == [chunk]


def test_a_long_chunk_is_cut_at_line_borders_and_keeps_its_name():
    lines = [f"    value_{number} = {number}" for number in range(40)]
    chunk = make_chunk("\n".join(lines), start_line=10)

    pieces = split_long_chunk(chunk, 100)

    assert len(pieces) > 1
    assert all(len(piece.text) <= 100 for piece in pieces)
    assert all(piece.symbol_name == "Invoice.total" for piece in pieces)
    assert all(piece.kind == "method" for piece in pieces)
    assert "\n".join(piece.text for piece in pieces) == chunk.text
    assert pieces[0].start_line == 10
    assert pieces[-1].end_line == chunk.end_line
    for earlier, later in pairwise(pieces):
        assert later.start_line == earlier.end_line + 1


def test_a_piece_line_range_matches_its_text():
    chunk = make_chunk("\n".join(f"line_{number}" for number in range(30)), start_line=5)

    for piece in split_long_chunk(chunk, 50):
        assert piece.end_line - piece.start_line + 1 == len(piece.text.split("\n"))


def test_a_line_longer_than_the_limit_is_cut_inside_the_line():
    minified = "x=1;" * 100
    chunk = make_chunk(f"short_line\n{minified}\nlast_line", start_line=1)

    pieces = split_long_chunk(chunk, 50)

    assert all(len(piece.text) <= 50 for piece in pieces)
    assert pieces[0].text == "short_line"
    assert "".join(piece.text for piece in pieces if piece.start_line == 2) == minified
    assert pieces[-1].text == "last_line"
    assert pieces[-1].start_line == 3


def test_blank_pieces_are_dropped():
    chunk = make_chunk("a = 1\n" + " " * 60 + "\nb = 2")

    pieces = split_long_chunk(chunk, 20)

    assert [piece.text for piece in pieces] == ["a = 1", "b = 2"]


def test_cutting_refuses_a_limit_below_one():
    with pytest.raises(ValueError):
        split_long_chunk(make_chunk("a = 1"), 0)


def test_cutting_many_chunks_keeps_their_order():
    first = make_chunk("a = 1\nb = 2", start_line=1)
    second = make_chunk("c = 3", start_line=3)

    pieces = split_long_chunks([first, second], 6)

    assert [piece.text for piece in pieces] == ["a = 1", "b = 2", "c = 3"]
