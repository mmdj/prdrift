"""Code chunks: the pieces a source file is cut into before they are embedded (PRD F-10).

Retrieval compares a requirement with pieces of code, not with whole files: a whole file mixes
many topics, and a long text is slow to embed. The best piece is one function, class or method,
which a syntax tree gives (adapters/retrieval/tree_sitter_chunker.py, ADR-0008). This module holds
the chunk itself and the two rules that need no parser: windows of lines for a file that cannot be
parsed, and cutting a chunk that is too long for the embedding model, in characters and in the
UTF-8 bytes of its search text.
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

# The longest "path :: symbol" line before a chunk's code in its search text. Real headers are far
# shorter; the cap keeps room for code under a byte limit even for a path of thousands of letters.
MAX_SEARCH_HEADER_CHARACTERS = 300
# A character is at most 4 bytes in UTF-8, so a byte limit below that cannot hold every character.
MAX_CHARACTER_BYTES = 4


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


def has_letter_or_digit(text: str) -> bool:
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
        if has_letter_or_digit(window_text):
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


def count_utf8_bytes(text: str) -> int:
    """Return the size of a text in UTF-8 bytes, as it is sent (a lone surrogate counts as "?")."""
    return len(text.encode("utf-8", errors="replace"))


def make_search_header(chunk: CodeChunk) -> str:
    """Return the "path :: symbol" line put before a chunk's code when it is embedded for search.

    The retrieval gate measured this header format (ADR-0025). The line is cut to
    MAX_SEARCH_HEADER_CHARACTERS, so a very long path still leaves room for the code.
    """
    header = f"{chunk.path} :: {chunk.symbol_name or 'top level'}"
    return header[:MAX_SEARCH_HEADER_CHARACTERS]


def make_search_text(chunk: CodeChunk) -> str:
    """Return the text a chunk is embedded as for code search: its header line, then its code."""
    return f"{make_search_header(chunk)}\n{chunk.text}"


def format_chunks_as_diff(chunks: Sequence[CodeChunk]) -> str:
    """Return the chunks as a diff of new files: each with its path and its line range.

    The retrieval gate's judge showed the check prompt the selected code in this form (ADR-0025,
    experiments/miss_cost.py), so the check of a PR over the size cap gets it the same way: every
    line is an added line, and the hunk header says where the chunk starts in its file.
    """
    sections = []
    for chunk in chunks:
        lines = chunk.text.splitlines()
        added_lines = "\n".join(f"+{line}" for line in lines)
        sections.append(
            f"diff --git a/{chunk.path} b/{chunk.path}\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            f"+++ b/{chunk.path}\n"
            f"@@ -0,0 +{chunk.start_line},{len(lines)} @@\n"
            f"{added_lines}\n"
        )
    return "".join(sections)


def cut_line(line: str, max_characters: int, max_bytes: int | None) -> list[str]:
    """Return one line cut into parts of at most max_characters characters and max_bytes bytes.

    It cuts between characters, never inside one: a Hebrew letter is 2 bytes, a CJK letter 3 and
    an emoji 4, and a half of one is not text.
    """
    parts: list[str] = []
    part_characters: list[str] = []
    part_bytes = 0
    for character in line:
        character_bytes = count_utf8_bytes(character)
        is_too_long = len(part_characters) == max_characters
        is_too_big = max_bytes is not None and part_bytes + character_bytes > max_bytes
        if part_characters and (is_too_long or is_too_big):
            parts.append("".join(part_characters))
            part_characters = []
            part_bytes = 0
        part_characters.append(character)
        part_bytes += character_bytes
    if part_characters:
        parts.append("".join(part_characters))
    return parts


def cut_to_utf8_bytes(text: str, max_bytes: int) -> str:
    """Return the longest start of the text that fits max_bytes in UTF-8, cut between characters."""
    if max_bytes < MAX_CHARACTER_BYTES:
        raise ValueError(f"max_bytes must be at least {MAX_CHARACTER_BYTES}, got {max_bytes}")
    if count_utf8_bytes(text) <= max_bytes:
        return text
    # The first part cut_line() gives is the longest start that fits; the rest is dropped.
    return cut_line(text, len(text), max_bytes)[0]


def find_code_byte_limit(chunk: CodeChunk, max_search_text_bytes: int | None) -> int | None:
    """Return how many UTF-8 bytes of code fit next to the chunk's header line, or None."""
    if max_search_text_bytes is None:
        return None
    # The header line and the line end after it.
    header_bytes = count_utf8_bytes(make_search_header(chunk)) + 1
    max_code_bytes = max_search_text_bytes - header_bytes
    if max_code_bytes < MAX_CHARACTER_BYTES:
        raise ValueError(
            f"max_search_text_bytes {max_search_text_bytes} leaves no room for code "
            f"after a header of {header_bytes} bytes"
        )
    return max_code_bytes


def split_long_chunk(
    chunk: CodeChunk, max_characters: int, max_search_text_bytes: int | None = None
) -> list[CodeChunk]:
    """Return the chunk cut at line borders into pieces that fit the embedding model.

    Each piece has at most max_characters characters, and with max_search_text_bytes its search
    text (header line and code, make_search_text) has at most that many UTF-8 bytes. A model may
    drop the rest of a long text without an error, so a long function would be judged by its first
    part only; Qwen3 on Cloudflare refuses it, and with it every chunk of the PR. A single line
    over a limit (such as minified code) is cut inside the line, since no line border is left.
    """
    if max_characters < 1:
        raise ValueError(f"max_characters must be at least 1, got {max_characters}")
    max_code_bytes = find_code_byte_limit(chunk, max_search_text_bytes)

    def fits(length: int, byte_count: int) -> bool:
        return length <= max_characters and (max_code_bytes is None or byte_count <= max_code_bytes)

    if fits(len(chunk.text), count_utf8_bytes(chunk.text)):
        return [chunk]

    pieces: list[CodeChunk] = []
    piece_lines: list[str] = []
    # The length and bytes of "\n".join(piece_lines), kept as lines are added, not joined each time.
    piece_length = 0
    piece_bytes = 0
    piece_start_line = chunk.start_line

    def add_piece(text: str, start_line: int, end_line: int) -> None:
        if has_letter_or_digit(text):
            pieces.append(
                chunk.model_copy(
                    update={"start_line": start_line, "end_line": end_line, "text": text}
                )
            )

    for line_number, line in enumerate(split_into_lines(chunk.text), start=chunk.start_line):
        line_bytes = count_utf8_bytes(line)
        # The piece is full when this line, with the line end before it, would not fit.
        if piece_lines and not fits(piece_length + 1 + len(line), piece_bytes + 1 + line_bytes):
            add_piece("\n".join(piece_lines), piece_start_line, line_number - 1)
            piece_lines = []
        if not fits(len(line), line_bytes):
            for part in cut_line(line, max_characters, max_code_bytes):
                add_piece(part, line_number, line_number)
            continue
        if piece_lines:
            piece_length += 1 + len(line)
            piece_bytes += 1 + line_bytes
        else:
            piece_start_line = line_number
            piece_length = len(line)
            piece_bytes = line_bytes
        piece_lines.append(line)
    if piece_lines:
        add_piece("\n".join(piece_lines), piece_start_line, chunk.end_line)
    return pieces


def split_long_chunks(
    chunks: list[CodeChunk], max_characters: int, max_search_text_bytes: int | None = None
) -> list[CodeChunk]:
    """Return every chunk cut to fit max_characters and max_search_text_bytes, in the same order."""
    pieces = []
    for chunk in chunks:
        pieces.extend(split_long_chunk(chunk, max_characters, max_search_text_bytes))
    return pieces
