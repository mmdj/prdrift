"""Tests for the code chunk rules that need no parser: windows of lines and cutting long chunks."""

from itertools import pairwise

import pytest

from prdrift.domain.code_chunks import (
    CodeChunk,
    count_utf8_bytes,
    cut_to_utf8_bytes,
    has_letter_or_digit,
    make_search_header,
    make_search_text,
    split_into_line_windows,
    split_into_lines,
    split_long_chunk,
    split_long_chunks,
)

# Qwen3 on Cloudflare reads at most 8,192 UTF-8 bytes per text (ADR-0023 point 5).
MAX_SEARCH_TEXT_BYTES = 8_192
MAX_CHUNK_CHARACTERS = 4_000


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
    assert not has_letter_or_digit("  }\n  );\n")
    assert has_letter_or_digit("}\n0")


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


# --- The UTF-8 byte limit of the search text ----------------------------------------------------

# A CJK letter is 3 bytes in UTF-8, a Hebrew letter 2 and an emoji 4.
CJK_LETTER = "\u6f22"
HEBREW_LETTER = "\u05d0"
EMOJI = "\U0001f600"


def assert_fits(pieces: list[CodeChunk], max_bytes: int = MAX_SEARCH_TEXT_BYTES) -> None:
    for piece in pieces:
        assert len(piece.text) <= MAX_CHUNK_CHARACTERS
        assert count_utf8_bytes(make_search_text(piece)) <= max_bytes


def test_the_search_text_is_the_header_line_then_the_code():
    chunk = make_chunk("return 1")

    assert make_search_text(chunk) == "src/billing.py :: Invoice.total\nreturn 1"


def test_top_level_code_gets_top_level_in_its_header():
    chunk = make_chunk("import os").model_copy(update={"symbol_name": None})

    assert make_search_header(chunk) == "src/billing.py :: top level"


def test_a_cjk_chunk_under_the_character_cap_but_over_the_bytes_is_split():
    # The probe of 2026-12-19: 3,026 characters of CJK text, 9,051 bytes with its header.
    lines = [f"# {CJK_LETTER * 59}" for _ in range(50)]
    chunk = make_chunk("\n".join(lines), start_line=7)
    assert len(chunk.text) < MAX_CHUNK_CHARACTERS
    assert count_utf8_bytes(make_search_text(chunk)) > MAX_SEARCH_TEXT_BYTES

    pieces = split_long_chunk(chunk, MAX_CHUNK_CHARACTERS, MAX_SEARCH_TEXT_BYTES)

    assert len(pieces) == 2
    assert_fits(pieces)
    # Cut at line borders: nothing lost, line numbers still match the text.
    assert "\n".join(piece.text for piece in pieces) == chunk.text
    assert pieces[0].start_line == 7
    assert pieces[-1].end_line == chunk.end_line
    for earlier, later in pairwise(pieces):
        assert later.start_line == earlier.end_line + 1


def test_an_emoji_chunk_under_the_character_cap_fits_the_bytes():
    lines = [f"x = '{EMOJI * 75}'" for _ in range(48)]
    chunk = make_chunk("\n".join(lines))
    assert len(chunk.text) <= MAX_CHUNK_CHARACTERS
    assert count_utf8_bytes(make_search_text(chunk)) > MAX_SEARCH_TEXT_BYTES

    pieces = split_long_chunk(chunk, MAX_CHUNK_CHARACTERS, MAX_SEARCH_TEXT_BYTES)

    assert len(pieces) == 2
    assert_fits(pieces)
    assert "\n".join(piece.text for piece in pieces) == chunk.text


def test_a_hebrew_function_at_the_character_cap_is_split_for_its_hebrew_name():
    # Hebrew is 2 bytes a letter, so 4,000 characters of it alone fit 8,192 bytes; the Hebrew
    # name in the header line is what pushes the search text over.
    lines = [f"# {HEBREW_LETTER * 78}" for _ in range(49)]
    chunk = make_chunk("\n".join(lines)).model_copy(update={"symbol_name": HEBREW_LETTER * 200})
    assert len(chunk.text) <= MAX_CHUNK_CHARACTERS
    assert count_utf8_bytes(chunk.text) < MAX_SEARCH_TEXT_BYTES
    assert count_utf8_bytes(make_search_text(chunk)) > MAX_SEARCH_TEXT_BYTES

    pieces = split_long_chunk(chunk, MAX_CHUNK_CHARACTERS, MAX_SEARCH_TEXT_BYTES)

    assert len(pieces) == 2
    assert_fits(pieces)
    assert all(piece.symbol_name == HEBREW_LETTER * 200 for piece in pieces)


def test_a_single_line_over_the_bytes_is_cut_between_characters():
    line = (CJK_LETTER + EMOJI + "a") * 1_000  # 8,000 bytes of mixed sizes in one line
    chunk = make_chunk(line)

    pieces = split_long_chunk(chunk, MAX_CHUNK_CHARACTERS, 2_000)

    assert len(pieces) > 1
    assert_fits(pieces, max_bytes=2_000)
    # No character was cut in half: the parts put together are the line again.
    assert "".join(piece.text for piece in pieces) == line
    assert all(piece.start_line == piece.end_line == 1 for piece in pieces)


def test_ascii_chunks_are_cut_as_before_by_characters_only():
    lines = [f"    value_{number} = {number}" for number in range(300)]
    chunk = make_chunk("\n".join(lines))

    with_bytes = split_long_chunk(chunk, MAX_CHUNK_CHARACTERS, MAX_SEARCH_TEXT_BYTES)

    # 4,000 ASCII characters are 4,000 bytes: the byte limit changes nothing.
    assert with_bytes == split_long_chunk(chunk, MAX_CHUNK_CHARACTERS)


def test_a_very_long_path_still_leaves_room_for_code():
    chunk = make_chunk("a = 1\nb = 2").model_copy(update={"path": CJK_LETTER * 5_000 + ".py"})

    pieces = split_long_chunk(chunk, MAX_CHUNK_CHARACTERS, MAX_SEARCH_TEXT_BYTES)

    assert [piece.text for piece in pieces] == ["a = 1\nb = 2"]
    assert_fits(pieces)


def test_a_byte_limit_without_room_for_a_character_is_refused():
    with pytest.raises(ValueError, match="leaves no room for code"):
        split_long_chunk(make_chunk("a = 1"), 100, 30)


def test_many_chunks_are_cut_by_bytes_in_order():
    first = make_chunk(CJK_LETTER * 10 + "\n" + CJK_LETTER * 10)
    second = make_chunk("c = 3")
    header_bytes = count_utf8_bytes(make_search_header(first)) + 1

    pieces = split_long_chunks([first, second], 100, header_bytes + 30)

    assert [piece.text for piece in pieces] == [CJK_LETTER * 10, CJK_LETTER * 10, "c = 3"]


# --- cut_to_utf8_bytes ---


def test_a_text_that_fits_the_bytes_is_returned_unchanged():
    assert cut_to_utf8_bytes("short text", 100) == "short text"


@pytest.mark.parametrize(
    ("text", "max_bytes", "expected"),
    [
        # Hebrew letters are 2 bytes: 7 bytes hold 3 of them, never half of the fourth.
        ("\u05e9\u05dc\u05d5\u05dd", 7, "\u05e9\u05dc\u05d5"),
        # An emoji is 4 bytes: 6 bytes hold "ab" and one emoji.
        ("ab\U0001f600\U0001f600", 6, "ab\U0001f600"),
        ("abcdefgh", 5, "abcde"),
    ],
)
def test_a_long_text_is_cut_between_characters(text, max_bytes, expected):
    cut_text = cut_to_utf8_bytes(text, max_bytes)

    assert cut_text == expected
    assert count_utf8_bytes(cut_text) <= max_bytes


def test_a_byte_limit_below_one_character_is_refused():
    with pytest.raises(ValueError, match="max_bytes must be at least 4"):
        cut_to_utf8_bytes("abc", 3)
