"""Tests for the code chunks of a PR: which files are cut, the changed mark, embedding and search."""

import ast
import inspect
from collections.abc import Sequence

import pytest

from prdrift.application import pull_request_chunks
from prdrift.application.accounting import JsonLinesLedger
from prdrift.application.check_pr import check_pr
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
from prdrift.domain.diff import ChangedFile, DroppedFile, LineRange, parse_unified_diff
from tests.fakes import FakeEmbedder, FakeLLMClient, make_requirement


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

    chunks = chunk_pull_request(
        [changed_file], reader, chunk_into_three_line_windows
    ).pull_request_chunks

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

    chunked = chunk_pull_request(deleted, reader, chunk_into_three_line_windows)

    assert chunked.pull_request_chunks == []
    # Nothing was meant to be read, so nothing is unread either.
    assert chunked.unread_files == []
    assert reader.read_paths == []


def test_a_renamed_file_is_read_and_chunked_at_its_new_path():
    reader = RecordingFileReader({"src/new.py": "value = 1\n"})
    renamed = make_changed_file("src/new.py", change_kind="renamed", previous_path="src/old.py")

    chunks = chunk_pull_request(
        [renamed], reader, chunk_into_three_line_windows
    ).pull_request_chunks

    assert reader.read_paths == ["src/new.py"]
    assert [(chunk.chunk.path, chunk.has_changed_lines) for chunk in chunks] == [
        ("src/new.py", False)
    ]


def test_a_binary_file_from_the_diff_is_not_read():
    reader = RecordingFileReader({})

    chunked = chunk_pull_request(
        [make_changed_file("logo.png", is_binary=True)], reader, chunk_into_three_line_windows
    )

    assert chunked.pull_request_chunks == []
    assert chunked.unread_files == []
    assert reader.read_paths == []


def test_a_file_with_a_nul_character_is_read_as_binary_and_not_chunked():
    reader = RecordingFileReader({"data.bin": "header\x00\x01\x02"})

    chunked = chunk_pull_request(
        [make_changed_file("data.bin")], reader, chunk_into_three_line_windows
    )

    assert chunked.pull_request_chunks == []
    assert chunked.unread_files == [DroppedFile(path="data.bin", reason="unreadable_at_head")]


def test_a_file_missing_at_the_head_is_skipped_and_the_others_still_chunked(caplog):
    reader = RecordingFileReader({"kept.py": "kept = 1\n"})

    chunked = chunk_pull_request(
        [make_changed_file("gone.py"), make_changed_file("kept.py")],
        reader,
        chunk_into_three_line_windows,
    )

    assert [chunk.chunk.path for chunk in chunked.pull_request_chunks] == ["kept.py"]
    assert chunked.unread_files == [DroppedFile(path="gone.py", reason="unreadable_at_head")]
    assert "gone.py: changed by the PR but not found at its head commit" in caplog.text


def test_an_unusable_file_is_skipped_with_its_reason(caplog):
    def read_head_file(path: str) -> str | None:
        raise UnusableFileError(f"{path} is not UTF-8 text")

    chunked = chunk_pull_request(
        [make_changed_file("legacy.cs")], read_head_file, chunk_into_three_line_windows
    )

    assert chunked.pull_request_chunks == []
    # What the file holds is not known: the caller turns a MISSING it may hold into NOT_VERIFIED.
    assert chunked.unread_files == [DroppedFile(path="legacy.cs", reason="unreadable_at_head")]
    assert "legacy.cs is not UTF-8 text" in caplog.text


def test_an_empty_file_gives_no_chunks():
    reader = RecordingFileReader({"empty.py": ""})

    assert (
        chunk_pull_request(
            [make_changed_file("empty.py")], reader, chunk_into_three_line_windows
        ).pull_request_chunks
        == []
    )


# --- the secret filter before the cut ---

# Built from parts, so that no real-looking key is one literal in the repository.
AWS_KEY_ID = "AKIA" + "Z7QX" + "PLMN" * 3
PRIVATE_KEY_BEGIN = "-----BEGIN RSA " + "PRIVATE KEY-----"
PRIVATE_KEY_END = "-----END RSA " + "PRIVATE KEY-----"
KEY_BODY_LINE = "MIIEpAIBAAKCAQEA" + "x9Lq" * 10


def test_a_secret_store_file_is_never_read():
    reader = RecordingFileReader({".env": f"KEY={AWS_KEY_ID}\n", "src/app.py": "x = 1\n"})
    changed_files = [
        make_changed_file(".env", change_kind="added"),
        make_changed_file("config/env.txt", previous_path="config/.env", change_kind="renamed"),
        make_changed_file("src/app.py"),
    ]

    chunks = chunk_pull_request(
        changed_files, reader, chunk_into_three_line_windows
    ).pull_request_chunks

    assert reader.read_paths == ["src/app.py"]
    assert [chunk.chunk.path for chunk in chunks] == ["src/app.py"]


def test_a_secret_on_a_changed_line_is_masked_and_its_chunk_stays_changed(caplog):
    text = "\n".join(
        [
            "import os",
            "",
            "",
            "",
            f'KEY_ID = "{AWS_KEY_ID}"',
            "",
        ]
    )
    reader = RecordingFileReader({"src/keys.py": text})
    changed_file = make_changed_file("src/keys.py", changed_line_ranges=((5, 5),))

    with caplog.at_level("INFO", logger="prdrift.application.pull_request_chunks"):
        chunks = chunk_pull_request(
            [changed_file], reader, chunk_into_three_line_windows
        ).pull_request_chunks

    # The window of lines 4-6 starts at line 5 once its blank line is trimmed: the key line has
    # kept its number.
    assert [(chunk.chunk.start_line, chunk.has_changed_lines) for chunk in chunks] == [
        (1, False),
        (5, True),
    ]
    assert 'KEY_ID = "[REDACTED:aws_access_key_id]"' in chunks[1].chunk.text
    assert all(AWS_KEY_ID not in chunk.chunk.text for chunk in chunks)
    assert "{'aws_access_key_id': 1}" in caplog.text
    assert AWS_KEY_ID not in caplog.text


def test_a_private_key_block_keeps_every_line_in_its_place():
    lines = ["a = 1", PRIVATE_KEY_BEGIN, KEY_BODY_LINE, KEY_BODY_LINE, PRIVATE_KEY_END, "b = 2"]
    reader = RecordingFileReader({"src/key.py": "\n".join(lines) + "\n"})
    changed_file = make_changed_file("src/key.py", changed_line_ranges=((6, 6),))

    chunks = chunk_pull_request(
        [changed_file], reader, chunk_into_three_line_windows
    ).pull_request_chunks

    assert [(chunk.chunk.start_line, chunk.chunk.end_line) for chunk in chunks] == [(1, 3), (4, 6)]
    assert chunks[1].has_changed_lines
    assert chunks[1].chunk.text.endswith("b = 2")
    assert all(KEY_BODY_LINE not in chunk.chunk.text for chunk in chunks)


def test_the_masked_secrets_are_counted_per_kind():
    lines = [f'KEY_ID = "{AWS_KEY_ID}"', PRIVATE_KEY_BEGIN, KEY_BODY_LINE, PRIVATE_KEY_END]
    reader = RecordingFileReader({"src/keys.py": "\n".join(lines) + "\n"})
    changed_file = make_changed_file("src/keys.py", changed_line_ranges=((1, 4),))

    chunked = chunk_pull_request([changed_file], reader, chunk_into_three_line_windows)

    assert chunked.masked_secret_counts == {"aws_access_key_id": 1, "private_key": 1}


def test_a_secret_only_on_an_unchanged_line_of_a_changed_file_is_counted():
    lines = ["import os", f'KEY_ID = "{AWS_KEY_ID}"', "", "", "", "value = 1"]
    reader = RecordingFileReader({"src/keys.py": "\n".join(lines) + "\n"})
    # The PR changed only line 6; the key on line 2 is old, but its chunk is still sent.
    changed_file = make_changed_file("src/keys.py", changed_line_ranges=((6, 6),))

    chunked = chunk_pull_request([changed_file], reader, chunk_into_three_line_windows)

    assert chunked.masked_secret_counts == {"aws_access_key_id": 1}
    assert all(AWS_KEY_ID not in chunk.chunk.text for chunk in chunked.pull_request_chunks)


def test_a_pull_request_without_secrets_counts_none():
    reader = RecordingFileReader({"a.py": "a = 1\n"})

    chunked = chunk_pull_request([make_changed_file("a.py")], reader, chunk_into_three_line_windows)

    assert chunked.masked_secret_counts == {}


def test_a_planted_secret_reaches_neither_the_llm_nor_the_embedder(tmp_path):
    # Both ways out of one PR: the diff into the check prompt, the head files into embeddings.
    diff = (
        "diff --git a/.env b/.env\n"
        "--- /dev/null\n"
        "+++ b/.env\n"
        "@@ -0,0 +1 @@\n"
        f"+KEY={AWS_KEY_ID}\n"
        "diff --git a/src/client.py b/src/client.py\n"
        "--- a/src/client.py\n"
        "+++ b/src/client.py\n"
        "@@ -1 +1,2 @@\n"
        " import boto3\n"
        f'+key_id = "{AWS_KEY_ID}"\n'
    )
    head_files: dict[str, str | None] = {
        ".env": f"KEY={AWS_KEY_ID}\n",
        "src/client.py": f'import boto3\nkey_id = "{AWS_KEY_ID}"\n',
    }
    fake_llm = FakeLLMClient('{"statuses": [], "undocumented_behaviour": []}')
    fake_embedder = FakeEmbedder()

    check_pr(
        [make_requirement()],
        diff,
        fake_llm,
        run_entries=[],
        ledger=JsonLinesLedger(tmp_path / "ledger.jsonl"),
    )
    chunks = chunk_pull_request(
        parse_unified_diff(diff), RecordingFileReader(head_files), chunk_into_three_line_windows
    ).pull_request_chunks
    embed_pull_request_chunks(chunks, fake_embedder)

    sent_texts = fake_llm.prompts + [text for call in fake_embedder.calls for text in call]
    assert sent_texts
    assert all(AWS_KEY_ID not in text for text in sent_texts)
    assert any("[REDACTED:aws_access_key_id]" in text for text in fake_embedder.calls[0])


# --- embed_pull_request_chunks ---


def test_a_pull_request_with_no_chunks_embeds_nothing():
    embedder = FakeEmbedder()

    index = embed_pull_request_chunks([], embedder)

    assert embedder.calls == []
    assert index.find_nearest(embedder.make_vector("anything"), 5, embedder.model_name) == []


def test_equal_chunks_of_one_run_are_embedded_once():
    embedder = FakeEmbedder()
    chunks = [
        make_pull_request_chunk("def total(): pass", True, path="a.py"),
        make_pull_request_chunk("def total(): pass", False, path="a.py"),
        make_pull_request_chunk("def refund(): pass", False, path="a.py"),
    ]

    index = embed_pull_request_chunks(chunks, embedder)

    assert embedder.calls == [
        ["a.py :: top level\ndef total(): pass", "a.py :: top level\ndef refund(): pass"]
    ]
    assert len(index.pull_request_chunks) == 3


def test_equal_code_in_two_files_is_two_texts_because_the_path_line_differs():
    embedder = FakeEmbedder()
    chunks = [
        make_pull_request_chunk("def total(): pass", False, path="a.py"),
        make_pull_request_chunk("def total(): pass", False, path="b.py"),
    ]

    embed_pull_request_chunks(chunks, embedder)

    assert embedder.calls == [
        ["a.py :: top level\ndef total(): pass", "b.py :: top level\ndef total(): pass"]
    ]


def test_a_chunk_is_embedded_with_its_path_and_symbol_line_first():
    # The header format the retrieval gate measured (ADR-0025, decision 3).
    embedder = FakeEmbedder()
    chunk = CodeChunk(
        path="src/billing.py",
        symbol_name="Invoice.total",
        kind="method",
        start_line=3,
        end_line=4,
        text="def total(self):\n    return self.amount",
    )

    embed_pull_request_chunks([PullRequestChunk(chunk=chunk, has_changed_lines=True)], embedder)

    assert embedder.calls == [
        ["src/billing.py :: Invoice.total\ndef total(self):\n    return self.amount"]
    ]


def test_chunks_are_embedded_in_batches_in_order():
    embedder = FakeEmbedder()
    chunks = [make_pull_request_chunk(f"value_{number} = {number}", False) for number in range(5)]

    embed_pull_request_chunks(chunks, embedder, batch_size=2)

    assert [len(call) for call in embedder.calls] == [2, 2, 1]
    assert [text for call in embedder.calls for text in call] == [
        f"a.py :: top level\n{chunk.chunk.text}" for chunk in chunks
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

    found = index.find_nearest(
        embedder.make_vector("a.py :: top level\nvalue_2 = 2"), 2, embedder.model_name
    )

    assert len(found) == 2
    assert found[0].pull_request_chunk.chunk.text == "value_2 = 2"
    assert found[0].similarity == pytest.approx(1.0)
    assert found[0].similarity >= found[1].similarity


def test_a_changed_chunk_wins_a_tie_even_when_it_comes_later_in_the_file():
    embedder = FakeEmbedder()
    # Equal search texts give equal vectors: a tie.
    unchanged = make_pull_request_chunk("def total(): pass", False, path="a.py")
    changed = make_pull_request_chunk("def total(): pass", True, path="a.py")
    index = embed_pull_request_chunks([unchanged, changed], embedder)

    found = index.find_nearest(
        embedder.make_vector("a.py :: top level\ndef total(): pass"), 2, embedder.model_name
    )

    assert [result.pull_request_chunk.has_changed_lines for result in found] == [True, False]


def test_the_search_limit_must_be_at_least_one():
    index = PullRequestCodeIndex([], [], "some-model")

    with pytest.raises(ValueError, match="limit"):
        index.find_nearest([1.0, 0.0], 0, "some-model")


def test_the_index_refuses_a_different_number_of_chunks_and_vectors():
    with pytest.raises(ValueError, match="exactly one vector"):
        PullRequestCodeIndex([make_pull_request_chunk("a = 1", False)], [], "some-model")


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
        "prdrift.application.snapshot_store",
        "prdrift.application.run_history",
        "prdrift.application.check_cache",
        "prdrift.application.accounting",
    }
    assert imported_modules & store_modules == set()
    assert not any(module.startswith("prdrift.adapters") for module in imported_modules)


def test_the_index_keeps_the_model_of_its_vectors():
    embedder = FakeEmbedder(model_name="cloudflare:@cf/qwen/qwen3-embedding-0.6b")

    index = embed_pull_request_chunks([make_pull_request_chunk("a = 1", False)], embedder)

    assert index.model_name == "cloudflare:@cf/qwen/qwen3-embedding-0.6b"


def test_a_question_of_another_model_is_refused_even_with_the_same_vector_size():
    # Qwen3 and voyage-4 both give vectors of 1024 numbers: only the model name tells them apart.
    chunk_embedder = FakeEmbedder(model_name="cloudflare:@cf/qwen/qwen3-embedding-0.6b")
    question_embedder = FakeEmbedder(model_name="voyage:voyage-4")
    index = embed_pull_request_chunks([make_pull_request_chunk("a = 1", False)], chunk_embedder)

    with pytest.raises(ValueError, match="voyage:voyage-4 with chunks embedded with cloudflare"):
        index.find_nearest(question_embedder.make_vector("a = 1"), 1, question_embedder.model_name)
