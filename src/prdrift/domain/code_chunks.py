"""Code chunks: the pieces a source file is cut into before they are embedded (PRD F-10).

Retrieval compares a requirement with pieces of code, not with whole files: a whole file mixes
many topics, and a long text is slow to embed. The best piece is one function, class or method,
which a syntax tree gives (adapters/retrieval/tree_sitter_chunker.py, ADR-0008). This module holds
the chunk itself and the two rules that need no parser: windows of lines for a file that cannot be
parsed, and cutting a chunk that is too long for the embedding model.
"""

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field

# What a chunk holds. "class" is any type definition: a class, an interface, a struct, an enum, a
# record. "top_level" is code outside every definition, such as imports and constants. "window" is
# a fixed window of lines from a file without a syntax tree.
ChunkKind = Literal["function", "method", "class", "top_level", "window"]

# Windows of lines for a file that cannot be parsed. Each window repeats the last lines of the one
# before, so a function cut by a window border is still whole in one of the two windows.
DEFAULT_WINDOW_LINES = 60
DEFAULT_WINDOW_OVERLAP_LINES = 10


class CodeChunk(BaseModel, frozen=True):
    """One piece of a source file, with the lines it came from."""

    path: str
    # The definition the chunk belongs to, with its enclosing classes ("Invoice.total"); None for
    # top-level code and windows. Every piece of a cut chunk keeps the name.
    symbol_name: str | None
    kind: ChunkKind
    # Line numbers count from 1, like the line numbers of a diff hunk; end_line is included.
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    text: str


class PullRequestChunk(BaseModel, frozen=True):
    """A chunk of a file the PR changed, and whether the PR changed any of its lines.

    Retrieval prefers changed chunks: the code a PR touched is what its check is about, and the
    rest of a changed file is context.
    """

    chunk: CodeChunk
    has_changed_lines: bool


def overlaps_line_ranges(chunk: CodeChunk, line_ranges: Sequence[tuple[int, int]]) -> bool:
    """Return True when any range (first and last line, both included) shares a line with the chunk."""
    return any(
        first_line <= chunk.end_line and last_line >= chunk.start_line
        for first_line, last_line in line_ranges
    )


def mark_changed_chunks(
    chunks: list[CodeChunk], changed_line_ranges: Sequence[tuple[int, int]]
) -> list[PullRequestChunk]:
    """Return the chunks in the same order, each marked by whether a changed line is inside it."""
    return [
        PullRequestChunk(
            chunk=chunk, has_changed_lines=overlaps_line_ranges(chunk, changed_line_ranges)
        )
        for chunk in chunks
    ]


def has_code_text(text: str) -> bool:
    """Return True when the text has a letter or a digit, not only spaces and brackets.

    A chunk of only "}" or blank lines means nothing to the model and would only cost time.
    """
    return any(character.isalnum() for character in text)


def split_into_lines(text: str) -> list[str]:
    """Return the lines of a source text, with Windows line ends turned into plain ones.

    Only "\\n" ends a line, as for git and for tree-sitter; str.splitlines() would also break at
    form feeds and other rare characters, and its line numbers would no longer match the diff.
    """
    return text.replace("\r\n", "\n").split("\n")


def trim_blank_lines(lines: list[str], first_index: int, last_index: int) -> tuple[int, int]:
    """Return the first and last index of the range without blank lines at either edge.

    An all-blank range comes back with the first index after the last one.
    """
    while first_index <= last_index and not lines[first_index].strip():
        first_index += 1
    while last_index >= first_index and not lines[last_index].strip():
        last_index -= 1
    return first_index, last_index


def split_into_line_windows(
    path: str,
    text: str,
    window_lines: int = DEFAULT_WINDOW_LINES,
    overlap_lines: int = DEFAULT_WINDOW_OVERLAP_LINES,
) -> list[CodeChunk]:
    """Return windows of window_lines lines, each sharing overlap_lines lines with the one before.

    A window with no code text is skipped, so an empty file gives no chunks.
    """
    if window_lines < 1:
        raise ValueError(f"window_lines must be at least 1, got {window_lines}")
    if not 0 <= overlap_lines < window_lines:
        raise ValueError(f"overlap_lines must be from 0 to {window_lines - 1}, got {overlap_lines}")
    lines = split_into_lines(text)
    step = window_lines - overlap_lines
    windows = []
    for start_index in range(0, len(lines), step):
        end_index = min(start_index + window_lines, len(lines))
        first_index, last_index = trim_blank_lines(lines, start_index, end_index - 1)
        window_text = "\n".join(lines[first_index : last_index + 1])
        if has_code_text(window_text):
            windows.append(
                CodeChunk(
                    path=path,
                    symbol_name=None,
                    kind="window",
                    start_line=first_index + 1,
                    end_line=last_index + 1,
                    text=window_text,
                )
            )
        if end_index == len(lines):
            # The last lines are in this window: one more would hold only lines already seen.
            break
    return windows


def split_long_chunk(chunk: CodeChunk, max_characters: int) -> list[CodeChunk]:
    """Return the chunk cut at line borders into pieces of at most max_characters characters.

    The embedding model reads only a limited input and drops the rest without an error, so a long
    function would be judged by its first part only. A single line longer than the limit (such as
    minified code) is cut inside the line, since no line border is left to cut at.
    """
    if max_characters < 1:
        raise ValueError(f"max_characters must be at least 1, got {max_characters}")
    if len(chunk.text) <= max_characters:
        return [chunk]

    pieces: list[CodeChunk] = []
    piece_lines: list[str] = []
    # The length of "\n".join(piece_lines), kept as lines are added rather than joined every time.
    piece_length = 0
    piece_start_line = chunk.start_line

    def add_piece(text: str, start_line: int, end_line: int) -> None:
        if has_code_text(text):
            pieces.append(
                chunk.model_copy(
                    update={"start_line": start_line, "end_line": end_line, "text": text}
                )
            )

    for line_number, line in enumerate(split_into_lines(chunk.text), start=chunk.start_line):
        # The piece is full when this line, with the line end before it, would not fit.
        if piece_lines and piece_length + 1 + len(line) > max_characters:
            add_piece("\n".join(piece_lines), piece_start_line, line_number - 1)
            piece_lines = []
        if len(line) > max_characters:
            for offset in range(0, len(line), max_characters):
                add_piece(line[offset : offset + max_characters], line_number, line_number)
            continue
        if piece_lines:
            piece_length += 1 + len(line)
        else:
            piece_start_line = line_number
            piece_length = len(line)
        piece_lines.append(line)
    if piece_lines:
        add_piece("\n".join(piece_lines), piece_start_line, chunk.end_line)
    return pieces


def split_long_chunks(chunks: list[CodeChunk], max_characters: int) -> list[CodeChunk]:
    """Return every chunk cut to at most max_characters characters, in the same order."""
    pieces = []
    for chunk in chunks:
        pieces.extend(split_long_chunk(chunk, max_characters))
    return pieces
