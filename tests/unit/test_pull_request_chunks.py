"""Tests for the code chunks of a PR: which files are cut, the changed mark, embedding and search."""

import ast
import inspect
from collections.abc import Sequence

import pytest

from prdrift.application import pull_request_chunks
from prdrift.application.diff_source import UnusableFileError
from prdrift.application.embedder import BadVectorError
from prdrift.application.pull_request_chunks import (
    PullRequestCodeIndex,
    chunk_pull_request,
    embed_pull_request_chunks,
)
from prdrift.domain.code_chunks import (
    CodeChunk,
    PullRequestChunk,
    mark_changed_chunks,
    split_into_line_windows,
)
from prdrift.domain.diff import ChangedFile, LineRange
from tests.fakes import FakeEmbedder


def chunk_into_three_line_windows(path: str, text: str) -> list[CodeChunk]:
    """A chunker without tree-sitter: windows of three lines, no overlap."""
    return split_into_line_windows(path, text, window_lines=3, overlap_lines=0)


def make_numbered_text(line_count: int) -> str:
    return "\n".join(f"line_{number} = {number}" for number in range(1, line_count + 1)) + "\n"


class RecordingFileReader:
    """Returns the text of known paths and remembers every path it was asked for."""

    def __init__(self, text_by_path: dict[str, str | None]) -> None:
        self.text_by_path = text_by_path
        self.read_paths: list[str] = []

    def __call__(self, path: str) -> str | None:
        self.read_paths.append(path)
        return self.text_by_path.get(path)


def make_changed_file(
    path: str,
    changed_line_ranges: tuple[LineRange, ...] = (),
    change_kind: str = "modified",
    **fields: object,
) -> ChangedFile:
    return ChangedFile.model_validate(
        {
            "path": path,
            "change_kind": change_kind,
            "changed_line_ranges": changed_line_ranges,
            **fields,
        }
    )


def make_pull_request_chunk(
    text: str, has_changed_lines: bool, path: str = "a.py"
) -> PullRequestChunk:
    chunk = CodeChunk(
        path=path, symbol_name=None, kind="window", start_line=1, end_line=1, text=text
    )
    return PullRequestChunk(chunk=chunk, has_changed_lines=has_changed_lines)


# --- chunk_pull_request ---


def test_chunks_that_hold_a_changed_line_are_marked():
    reader = RecordingFileReader({"src/billing.py": make_numbered_text(9)})
    changed_file = make_changed_file("src/billing.py", changed_line_ranges=((5, 5),))

    chunks = chunk_pull_request([changed_file], reader, chunk_into_three_line_windows)

    assert [(chunk.chunk.start_line, chunk.has_changed_lines) for chunk in chunks] == [
        (1, False),
        (4, True),
        (7, False),
    ]


def test_a_changed_range_across_a_chunk_border_marks_both_chunks():
    chunks = split_into_line_windows("a.py", make_numbered_text(6), 3, 0)

    marked = mark_changed_chunks(chunks, [(3, 4)])

    assert [chunk.has_changed_lines for chunk in marked] == [True, True]


def test_only_the_changed_files_given_are_read():
    reader = RecordingFileReader({"a.py": "a = 1\n", "b.py": "b = 2\n", "c.py": "c = 3\n"})

    chunk_pull_request(
        [make_changed_file("a.py"), make_changed_file("c.py")],
        reader,
        chunk_into_three_line_windows,
    )

    assert reader.read_paths == ["a.py", "c.py"]


def test_a_pull_request_that_only_deletes_files_has_no_chunks_and_reads_nothing():
    reader = RecordingFileReader({})
    deleted = [make_changed_file("old.py", change_kind="deleted")]

    assert chunk_pull_request(deleted, reader, chunk_into_three_line_windows) == []
    assert reader.read_paths == []


def test_a_renamed_file_is_read_and_chunked_at_its_new_path():
    reader = RecordingFileReader({"src/new.py": "value = 1\n"})
    renamed = make_changed_file("src/new.py", change_kind="renamed", previous_path="src/old.py")

    chunks = chunk_pull_request([renamed], reader, chunk_into_three_line_windows)

    assert reader.read_paths == ["src/new.py"]
    assert [(chunk.chunk.path, chunk.has_changed_lines) for chunk in chunks] == [
        ("src/new.py", False)
    ]


def test_a_binary_file_from_the_diff_is_not_read():
    reader = RecordingFileReader({})

    chunks = chunk_pull_request(
        [make_changed_file("logo.png", is_binary=True)], reader, chunk_into_three_line_windows
    )

    assert chunks == []
    assert reader.read_paths == []


def test_a_file_with_a_nul_character_is_read_as_binary_and_not_chunked():
    reader = RecordingFileReader({"data.bin": "header\x00\x01\x02"})

    assert (
        chunk_pull_request([make_changed_file("data.bin")], reader, chunk_into_three_line_windows)
        == []
    )


def test_a_file_missing_at_the_head_is_skipped_and_the_others_still_chunked(caplog):
    reader = RecordingFileReader({"kept.py": "kept = 1\n"})

    chunks = chunk_pull_request(
        [make_changed_file("gone.py"), make_changed_file("kept.py")],
        reader,
        chunk_into_three_line_windows,
    )

    assert [chunk.chunk.path for chunk in chunks] == ["kept.py"]
    assert "gone.py: changed by the PR but not found at its head commit" in caplog.text


def test_an_unusable_file_is_skipped_with_its_reason(caplog):
    def read_head_file(path: str) -> str | None:
        raise UnusableFileError(f"{path} is not UTF-8 text")

    chunks = chunk_pull_request(
        [make_changed_file("legacy.cs")], read_head_file, chunk_into_three_line_windows
    )

    assert chunks == []
    assert "legacy.cs is not UTF-8 text" in caplog.text


def test_an_empty_file_gives_no_chunks():
    reader = RecordingFileReader({"empty.py": ""})

    assert (
        chunk_pull_request([make_changed_file("empty.py")], reader, chunk_into_three_line_windows)
        == []
    )


# --- embed_pull_request_chunks ---


def test_a_pull_request_with_no_chunks_embeds_nothing():
    embedder = FakeEmbedder()

    index = embed_pull_request_chunks([], embedder)

    assert embedder.calls == []
    assert index.find_nearest(embedder.make_vector("anything"), limit=5) == []


def test_equal_chunks_of_one_run_are_embedded_once():
    embedder = FakeEmbedder()
    chunks = [
        make_pull_request_chunk("def total(): pass", True, path="a.py"),
        make_pull_request_chunk("def total(): pass", False, path="b.py"),
        make_pull_request_chunk("def refund(): pass", False),
    ]

    index = embed_pull_request_chunks(chunks, embedder)

    assert embedder.calls == [["def total(): pass", "def refund(): pass"]]
    assert len(index.pull_request_chunks) == 3


def test_chunks_are_embedded_in_batches_in_order():
    embedder = FakeEmbedder()
    chunks = [make_pull_request_chunk(f"value_{number} = {number}", False) for number in range(5)]

    embed_pull_request_chunks(chunks, embedder, batch_size=2)

    assert [len(call) for call in embedder.calls] == [2, 2, 1]
    assert [text for call in embedder.calls for text in call] == [
        chunk.chunk.text for chunk in chunks
    ]


def test_a_batch_size_below_one_is_refused():
    with pytest.raises(ValueError, match="batch_size"):
        embed_pull_request_chunks([], FakeEmbedder(), batch_size=0)


class ShortAnswerEmbedder(FakeEmbedder):
    """Returns one vector fewer than it was given texts."""

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return super().embed(texts)[:-1]


def test_an_embedder_that_returns_too_few_vectors_is_an_error():
    chunks = [make_pull_request_chunk("a = 1", False), make_pull_request_chunk("b = 2", False)]

    with pytest.raises(BadVectorError, match="expected 2 vectors, got 1"):
        embed_pull_request_chunks(chunks, ShortAnswerEmbedder())


# --- PullRequestCodeIndex ---


def test_the_search_returns_the_most_similar_chunk_first():
    embedder = FakeEmbedder()
    chunks = [make_pull_request_chunk(f"value_{number} = {number}", False) for number in range(4)]
    index = embed_pull_request_chunks(chunks, embedder)

    found = index.find_nearest(embedder.make_vector("value_2 = 2"), limit=2)

    assert len(found) == 2
    assert found[0].pull_request_chunk.chunk.text == "value_2 = 2"
    assert found[0].similarity == pytest.approx(1.0)
    assert found[0].similarity >= found[1].similarity


def test_a_changed_chunk_wins_a_tie_even_when_it_comes_later_in_the_file():
    embedder = FakeEmbedder()
    unchanged = make_pull_request_chunk("def total(): pass", False, path="a.py")
    changed = make_pull_request_chunk("def total(): pass", True, path="b.py")
    index = embed_pull_request_chunks([unchanged, changed], embedder)

    found = index.find_nearest(embedder.make_vector("def total(): pass"), limit=2)

    assert [result.pull_request_chunk.chunk.path for result in found] == ["b.py", "a.py"]


def test_the_search_limit_must_be_at_least_one():
    index = PullRequestCodeIndex([], [])

    with pytest.raises(ValueError, match="limit"):
        index.find_nearest([1.0, 0.0], limit=0)


def test_the_index_refuses_a_different_number_of_chunks_and_vectors():
    with pytest.raises(ValueError, match="exactly one vector"):
        PullRequestCodeIndex([make_pull_request_chunk("a = 1", False)], [])


# --- OQ-11: nothing of the code is stored ---


def test_the_module_imports_no_store():
    source = inspect.getsource(pull_request_chunks)
    imported_modules = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module is not None:
            imported_modules.add(node.module)
        elif isinstance(node, ast.Import):
            imported_modules.update(alias.name for alias in node.names)

    store_modules = {
        "prdrift.application.section_index",
        "prdrift.application.snapshot_store",
        "prdrift.application.run_history",
        "prdrift.application.check_cache",
        "prdrift.application.accounting",
    }
    assert imported_modules & store_modules == set()
    assert not any(module.startswith("prdrift.adapters") for module in imported_modules)
