"""Tests for the held-out sets of the retrieval gate: other codebases and the pairs file."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from experiments.code_retrieval import (
    ChunkPool,
    ModelSource,
    RunSettings,
    build_codebase_pool,
    build_pool_for_pairs,
    format_chunk_texts,
    format_report,
    rank_in_codebase,
    run_setups,
    score_rankings,
)
from experiments.codebase_pool import (
    Codebase,
    chunk_folder,
    chunk_frozen_copy,
    is_package_file,
    make_codebase,
)
from experiments.miss_cost import (
    ChunkReference,
    GateItem,
    read_gate_items,
    read_repository_specs,
)
from prdrift.domain.code_chunks import CodeChunk
from prdrift.domain.snapshot import compute_sha256
from tests.unit.test_code_retrieval import KeywordEmbedder

HELDOUT_B_PATH = Path("experiments/data/heldout_b_slova_pairs.json")


def make_chunk(
    path: str, symbol: str | None, text: str, start_line: int, end_line: int
) -> CodeChunk:
    return CodeChunk(
        path=path,
        symbol_name=symbol,
        kind="function",
        start_line=start_line,
        end_line=end_line,
        text=text,
    )


def make_item(item_id: str, parts: list[ChunkReference]) -> GateItem:
    return GateItem(
        item_id=item_id,
        is_negative=False,
        path=parts[0].path,
        parts=tuple(parts),
        texts={"en": f"{item_id} alpha", "he": f"{item_id} alpha"},
    )


def write_pairs(
    path: Path, items: list[dict[str, object]], repositories: dict[str, object]
) -> Path:
    path.write_text(json.dumps({"repositories": repositories, "items": items}), encoding="utf-8")
    return path


# --- codebase_pool -------------------------------------------------------------------------


def test_package_files_leave_out_tests_vendored_code_and_other_folders() -> None:
    package = ("src/flask", "pytest.py")

    assert is_package_file("src/flask/app.py", package)
    assert is_package_file("pytest.py", package)
    assert not is_package_file("src/flask/tests/test_app.py", package)
    assert not is_package_file("src/flask/packages/urllib3/pool.py", package)
    assert not is_package_file("src/flask/test_helpers.py", package)
    assert not is_package_file("src/flask/conftest.py", package)
    assert not is_package_file("src/flaskext/app.py", package)
    assert not is_package_file("docs/conf.py", package)
    assert not is_package_file("src/flask/app.pyi", package)


def test_chunk_folder_cuts_only_package_files_with_posix_paths(tmp_path: Path) -> None:
    (tmp_path / "pkg" / "tests").mkdir(parents=True)
    (tmp_path / "pkg" / "core.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    (tmp_path / "pkg" / "tests" / "test_core.py").write_text(
        "def test_alpha():\n    pass\n", encoding="utf-8"
    )
    (tmp_path / "setup.py").write_text("def setup():\n    pass\n", encoding="utf-8")

    chunks_by_path = chunk_folder(tmp_path, ("pkg",))

    assert list(chunks_by_path) == ["pkg/core.py"]
    assert chunks_by_path["pkg/core.py"][0].symbol_name == "alpha"


def test_codebase_name_is_repository_and_short_commit() -> None:
    codebase = Codebase("psf/requests", "0192aac24123735b3eaf9b08df46429bb770c283", ("requests",))

    assert codebase.name == "psf/requests@0192aac24123"


def make_frozen_copy(tmp_path: Path) -> Codebase:
    """Return a frozen copy of two files: a Python function and an HTML page."""
    folder = tmp_path / "copy"
    (folder / "pkg").mkdir(parents=True)
    (folder / "pkg" / "core.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    page = "\n".join(f"<p>line {number}</p>" for number in range(1, 81)) + "\n"
    (folder / "page.html").write_text(page, encoding="utf-8")
    hashes = {
        path: compute_sha256((folder / path).read_bytes()) for path in ("pkg/core.py", "page.html")
    }
    spec = {"local_folder": "copy", "files": hashes}
    return make_codebase("local/demo", "frozen-1", spec)


def test_a_frozen_copy_is_cut_whole_and_html_becomes_windows(tmp_path: Path) -> None:
    codebase = make_frozen_copy(tmp_path)

    chunks_by_path = chunk_frozen_copy(codebase, repo_root=tmp_path)

    assert codebase.name == "local/demo@frozen-1"
    assert chunks_by_path["pkg/core.py"][0].symbol_name == "alpha"
    assert {chunk.kind for chunk in chunks_by_path["page.html"]} == {"window"}
    assert len(chunks_by_path["page.html"]) > 1


def test_a_changed_or_missing_file_of_a_frozen_copy_stops_the_run(tmp_path: Path) -> None:
    codebase = make_frozen_copy(tmp_path)
    (tmp_path / "copy" / "pkg" / "core.py").write_text(
        "def alpha():\n    return 2\n", encoding="utf-8"
    )

    with pytest.raises(ValueError, match="pkg/core.py changed after the set was frozen"):
        chunk_frozen_copy(codebase, repo_root=tmp_path)

    (tmp_path / "copy" / "pkg" / "core.py").unlink()
    with pytest.raises(FileNotFoundError, match="pkg/core.py is missing"):
        chunk_frozen_copy(codebase, repo_root=tmp_path)


def test_a_git_spec_makes_a_codebase_with_package_paths() -> None:
    codebase = make_codebase("org/repo", "abcdef1234567890", {"package_paths": ["pkg"]})

    assert codebase.package_paths == ("pkg",)
    assert codebase.local_folder is None
    assert codebase.name == "org/repo@abcdef123456"


# --- reading a held-out pairs file ---------------------------------------------------------


def test_pairs_with_repository_and_commit_and_package_paths_are_read(tmp_path: Path) -> None:
    path = write_pairs(
        tmp_path / "pairs.json",
        [
            {
                "id": "T1",
                "repository": "org/repo",
                "commit": "abc",
                "path": "pkg/core.py",
                "symbol": "alpha",
                "contains": "return 1",
                "en": "alpha",
                "he": "alpha",
            }
        ],
        {"org/repo": {"package_paths": ["pkg"], "licence": "MIT"}},
    )

    item = read_gate_items(path)[0]

    assert (item.repository, item.commit) == ("org/repo", "abc")
    assert item.parts == (ChunkReference("pkg/core.py", "alpha", "return 1"),)
    assert read_repository_specs(path) == {"org/repo": {"package_paths": ["pkg"], "licence": "MIT"}}


def test_a_window_pair_is_named_by_its_line_and_a_pair_with_neither_is_refused(
    tmp_path: Path,
) -> None:
    window: dict[str, object] = {
        "id": "W1",
        "path": "page.html",
        "contains": "line 7",
        "en": "a",
        "he": "a",
    }
    nothing: dict[str, object] = {"id": "W2", "path": "page.html", "en": "a", "he": "a"}

    item = read_gate_items(write_pairs(tmp_path / "window.json", [window], {}))[0]

    assert item.parts == (ChunkReference("page.html", None, "line 7"),)
    with pytest.raises(ValueError, match="names no symbol and no line it contains"):
        read_gate_items(write_pairs(tmp_path / "nothing.json", [nothing], {}))


def test_alternative_lines_are_read_for_single_and_multi_pairs(tmp_path: Path) -> None:
    single: dict[str, object] = {
        "id": "S1",
        "path": "page.html",
        "contains": "a",
        "also_contains": ["b"],
        "en": "x",
        "he": "x",
    }
    multi: dict[str, object] = {
        "id": "M1",
        "parts": [
            {"path": "page.html", "contains": "c", "also_contains": ["d", "e"]},
            {"path": "core.py", "symbol": "alpha"},
        ],
        "en": "x",
        "he": "x",
    }

    items = read_gate_items(write_pairs(tmp_path / "pairs.json", [single, multi], {}))

    assert items[0].parts[0].also_contains == ("b",)
    assert items[1].parts[0].also_contains == ("d", "e")
    assert items[1].parts[1].also_contains == ()


def test_a_pairs_file_mixing_repositories_or_missing_a_commit_is_refused(tmp_path: Path) -> None:
    base = {"path": "pkg/core.py", "symbol": "alpha", "en": "a", "he": "a"}
    mixed = write_pairs(
        tmp_path / "mixed.json",
        [{"id": "T1", **base, "repository": "org/repo", "commit": "abc"}, {"id": "T2", **base}],
        {},
    )
    no_commit = write_pairs(
        tmp_path / "no_commit.json", [{"id": "T1", **base, "repository": "org/repo"}], {}
    )

    with pytest.raises(ValueError, match="every pair names its repository or none"):
        read_gate_items(mixed)
    with pytest.raises(ValueError, match="needs a commit"):
        read_gate_items(no_commit)


def test_the_dev_pairs_file_has_no_repositories() -> None:
    assert read_repository_specs() == {}
    assert all(item.repository is None for item in read_gate_items())


# --- pool and ranking over several codebases ------------------------------------------------


def build_two_codebase_pool() -> tuple[ChunkPool, list[GateItem]]:
    chunks_by_codebase = {
        "one@1": {
            "pkg/a.py": [
                make_chunk("pkg/a.py", "alpha", "def alpha(): alpha", 1, 1),
                make_chunk("pkg/a.py", "shared", "def shared(): beta", 2, 2),
            ]
        },
        "two@2": {
            "pkg/a.py": [
                make_chunk("pkg/a.py", "shared", "def shared(): beta", 1, 1),
                make_chunk("pkg/a.py", "gamma", "def gamma(): alpha alpha", 2, 2),
            ]
        },
    }
    items = [
        make_item("T1", [ChunkReference("pkg/a.py", "alpha")]),
        make_item("T2", [ChunkReference("pkg/a.py", "gamma")]),
    ]
    pool = build_codebase_pool(chunks_by_codebase, {"T1": "one@1", "T2": "two@2"}, items)
    return pool, items


def test_a_text_shared_by_two_codebases_is_stored_once_and_belongs_to_both() -> None:
    pool, _items = build_two_codebase_pool()

    assert pool.texts == ["def alpha(): alpha", "def shared(): beta", "def gamma(): alpha alpha"]
    assert pool.indexes_by_codebase == {"one@1": [0, 1], "two@2": [1, 2]}
    assert pool.part_indexes == {"T1": [0], "T2": [2]}


def test_the_same_text_in_another_file_keeps_its_own_path_and_name() -> None:
    same_text = "def __init__(self): pass"
    chunks_by_codebase = {
        "one@1": {"pkg/a.py": [make_chunk("pkg/a.py", "A.__init__", same_text, 1, 1)]},
        "two@2": {"lib/b.py": [make_chunk("lib/b.py", "B.__init__", same_text, 1, 1)]},
    }
    items = [
        make_item("T1", [ChunkReference("pkg/a.py", "A.__init__")]),
        make_item("T2", [ChunkReference("lib/b.py", "B.__init__")]),
    ]

    pool = build_codebase_pool(chunks_by_codebase, {"T1": "one@1", "T2": "two@2"}, items)

    assert pool.paths == ["pkg/a.py", "lib/b.py"]
    assert pool.symbols == ["A.__init__", "B.__init__"]
    assert format_chunk_texts(pool, "header")[1].startswith("lib/b.py :: B.__init__")
    assert pool.part_indexes == {"T1": [0], "T2": [1]}


def build_split_function_pool() -> tuple[ChunkPool, list[GateItem]]:
    """Return a pool where a function is split between two windows; either counts as its part.

    Four more windows make the pool bigger than the top 5, so a part can fall out of it.
    """
    windows = [
        make_chunk("page.html", None, "start of draw\nfirst half only", 1, 10),
        make_chunk("page.html", None, "second half only\nend of draw", 11, 20),
        make_chunk("page.html", None, "unrelated window", 21, 30),
        *(
            make_chunk(
                "page.html", None, f"filler window {number}", 21 + 10 * number, 30 + 10 * number
            )
            for number in range(1, 5)
        ),
    ]
    single = GateItem(
        item_id="S1",
        is_negative=False,
        path="page.html",
        parts=(ChunkReference("page.html", None, "first half only", ("second half only",)),),
        texts={"en": "draw", "he": "draw"},
    )
    multi = GateItem(
        item_id="M1",
        is_negative=False,
        path="page.html",
        parts=(
            ChunkReference("page.html", None, "first half only", ("second half only",)),
            ChunkReference("page.html", None, "unrelated window"),
        ),
        texts={"en": "draw", "he": "draw"},
    )
    pool = build_codebase_pool(
        {"one@1": {"page.html": windows}}, {"S1": "one@1", "M1": "one@1"}, [single, multi]
    )
    return pool, [single, multi]


def test_finding_the_other_half_of_a_split_function_counts_as_finding_it() -> None:
    pool, items = build_split_function_pool()

    # The second half (index 1) comes first; the named first half (index 0) is last, outside
    # the top 5, so the multi-chunk item is complete only through its alternative.
    ranking = [1, 2, 3, 4, 5, 6, 0]
    scores = score_rankings(items, pool, [ranking, ranking])

    assert pool.alternative_indexes == {"S1": [[1]], "M1": [[1], []]}
    assert scores.single_places == {"S1": 1}
    assert scores.all_parts_share == 1.0


def test_without_an_alternative_the_other_half_is_a_miss() -> None:
    pool, items = build_split_function_pool()
    pool.alternative_indexes.clear()

    ranking = [1, 2, 3, 4, 5, 6, 0]
    scores = score_rankings(items, pool, [ranking, ranking])

    assert scores.single_places == {"S1": 7}
    assert scores.all_parts_share == 0.0
    assert scores.any_part_share == 1.0


def test_an_alternative_line_that_names_no_chunk_is_refused() -> None:
    windows = {"page.html": [make_chunk("page.html", None, "only window", 1, 10)]}
    item = GateItem(
        item_id="S1",
        is_negative=False,
        path="page.html",
        parts=(ChunkReference("page.html", None, "only window", ("not in any window",)),),
        texts={"en": "x", "he": "x"},
    )

    with pytest.raises(ValueError, match="0 chunks"):
        build_codebase_pool({"one@1": windows}, {"S1": "one@1"}, [item])


def test_an_item_is_ranked_only_inside_its_own_codebase() -> None:
    pool, _items = build_two_codebase_pool()
    vectors = [[1.0, 0.0], [0.0, 1.0], [1.0, 0.0]]

    ranking = rank_in_codebase("T1", [1.0, 0.0], vectors, pool)

    # Chunk 2 matches T1's query as well as chunk 0 does, but it is in the other codebase.
    assert ranking == [0, 1]


def test_a_part_whose_file_is_not_in_its_codebase_is_refused() -> None:
    chunks_by_codebase = {"one@1": {"pkg/a.py": [make_chunk("pkg/a.py", "alpha", "x", 1, 1)]}}
    item = make_item("T1", [ChunkReference("pkg/b.py", "alpha")])

    with pytest.raises(ValueError, match="pkg/b.py is not in its codebase"):
        build_codebase_pool(chunks_by_codebase, {"T1": "one@1"}, [item])


def test_a_run_over_codebases_scores_each_item_in_its_own_pool(tmp_path: Path) -> None:
    pool, items = build_two_codebase_pool()
    embedder = KeywordEmbedder(["alpha", "beta"])
    source = ModelSource("keyword-model", "rev", embedder, embedder, is_remote=False)
    settings = RunSettings(["raw"], cache_dir=tmp_path)

    results = run_setups(["keyword-model"], items, pool, settings, open_model=lambda _n: source)
    report = format_report(results, pool, "cpu", datetime(2026, 12, 11, tzinfo=UTC))

    assert results.errors == {}
    assert {row.language for row in results.rows} == {"en", "he"}
    # Each pool holds two chunks, so no place can be worse than 2.
    assert all(max(row.scores.single_places.values()) <= 2 for row in results.rows)
    assert "code: 2 codebases" in report


# --- set (b) ------------------------------------------------------------------------------


def test_set_b_follows_its_rules() -> None:
    items = read_gate_items(HELDOUT_B_PATH)
    stored = json.loads(HELDOUT_B_PATH.read_text(encoding="utf-8"))
    spec = stored["repositories"]["local/slova"]

    assert "FROZEN on 2026-12-11" in stored["description"]
    assert len(items) == 26
    assert [item.item_id for item in items if item.is_negative] == [
        "B21",
        "B22",
        "B23",
        "B24",
        "B25",
    ]
    positives = [item for item in items if not item.is_negative]
    assert sum(1 for item in positives if not item.is_multi_chunk) == 9
    assert sum(1 for item in positives if item.is_multi_chunk) == 12
    assert all(item.repository == "local/slova" for item in items)
    assert all(len(item.parts) <= 5 for item in items)
    assert len(spec["files"]) == 5
    assert all(len(file_hash) == 64 for file_hash in spec["files"].values())


def has_set_b_copy() -> bool:
    """Say whether the frozen copy of set (b) is on this machine (it is git-ignored)."""
    spec = json.loads(HELDOUT_B_PATH.read_text(encoding="utf-8"))["repositories"]["local/slova"]
    return Path(spec["local_folder"]).is_dir()


@pytest.mark.skipif(not has_set_b_copy(), reason="frozen copy of set (b) absent (data/heldout_b)")
def test_every_part_of_set_b_resolves_to_one_chunk_of_its_pool() -> None:
    items = read_gate_items(HELDOUT_B_PATH)

    pool = build_pool_for_pairs(items, HELDOUT_B_PATH)

    positives = [item for item in items if not item.is_negative]
    assert set(pool.part_indexes) == {item.item_id for item in positives}
    for item in positives:
        assert len(set(pool.part_indexes[item.item_id])) == len(item.parts)
