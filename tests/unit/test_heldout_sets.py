"""Tests for the held-out sets of the retrieval gate: other codebases, task choice, pairs file."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from experiments import swe_bench_tasks
from experiments.code_retrieval import (
    ChunkPool,
    ModelSource,
    RunSettings,
    build_bm25_indexes,
    build_codebase_pool,
    build_pool_for_pairs,
    format_chunk_texts,
    format_report,
    rank_in_codebase,
    run_setups,
    score_rankings,
)
from experiments.codebase_pool import (
    REPOSITORIES_DIR,
    Codebase,
    chunk_folder,
    chunk_frozen_copy,
    find_commit_folder,
    is_package_file,
    make_codebase,
)
from experiments.miss_cost import (
    ChunkReference,
    GateItem,
    read_gate_items,
    read_repository_specs,
)
from experiments.swe_bench_tasks import (
    DATASET_REVISION,
    choose_tasks,
    download_tasks,
    find_answer_parts,
    find_base_lines,
    is_behaviour_line,
    name_part,
    split_patch_by_file,
)
from prdrift.domain.code_chunks import CodeChunk
from prdrift.domain.snapshot import compute_sha256
from tests.unit.test_code_retrieval import KeywordEmbedder

HELDOUT_A_PATH = Path("experiments/data/heldout_a_swe_bench_pairs.json")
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


# --- swe_bench_tasks: which chunks a gold patch changes -----------------------------------

GOLD_PATCH = """diff --git a/pkg/core.py b/pkg/core.py
--- a/pkg/core.py
+++ b/pkg/core.py
@@ -1,4 +1,5 @@
 import os
+import sys
 def alpha():
-    return 1
+    return 2
@@ -10,3 +11,4 @@ def beta():
     x = 1
+    y = 2
     return x
diff --git a/pkg/other.py b/pkg/other.py
--- a/pkg/other.py
+++ b/pkg/other.py
@@ -5,2 +5,2 @@
-from a import b
+from a import c
"""


def test_patch_is_split_by_file() -> None:
    sections = split_patch_by_file(GOLD_PATCH)

    assert list(sections) == ["pkg/core.py", "pkg/other.py"]
    assert sections["pkg/other.py"].startswith("+++ b/pkg/other.py")


def test_base_lines_are_removed_lines_and_the_line_before_an_insertion() -> None:
    sections = split_patch_by_file(GOLD_PATCH)

    # Line 3 ("return 1") is removed; the import added after line 1 does not count; "y = 2" is
    # inserted after line 10.
    assert find_base_lines(sections["pkg/core.py"]) == {3, 10}
    assert find_base_lines(sections["pkg/other.py"]) == set()


def test_blank_and_import_lines_do_not_count_as_behaviour() -> None:
    assert is_behaviour_line("    return x")
    assert not is_behaviour_line("   ")
    assert not is_behaviour_line("    from seaborn._core.scales import Nominal")
    assert not is_behaviour_line("import os")
    assert is_behaviour_line("imported = True")


def test_answer_parts_are_the_function_chunks_the_patch_changes() -> None:
    chunks_by_path = {
        "pkg/core.py": [
            make_chunk("pkg/core.py", None, "import os", 1, 1),
            make_chunk("pkg/core.py", "alpha", "def alpha():\n    return 1", 2, 3),
            make_chunk("pkg/core.py", "beta", "def beta():\n    x = 1\n    return x", 9, 11),
        ],
        "pkg/other.py": [make_chunk("pkg/other.py", None, "from a import b", 5, 5)],
    }

    answer = find_answer_parts(chunks_by_path, GOLD_PATCH, ("pkg",))

    assert answer == (
        name_part(chunks_by_path["pkg/core.py"][1], chunks_by_path["pkg/core.py"]),
        name_part(chunks_by_path["pkg/core.py"][2], chunks_by_path["pkg/core.py"]),
    )


def test_a_patch_outside_the_package_or_only_at_top_level_is_skipped() -> None:
    top_level_only = {"pkg/other.py": [make_chunk("pkg/other.py", None, "X = 1", 5, 5)]}
    patch = "--- a/pkg/other.py\n+++ b/pkg/other.py\n@@ -5,1 +5,1 @@\n-X = 1\n+X = 2\n"

    assert find_answer_parts(top_level_only, patch, ("pkg",)) == (
        "patch touches no function or method"
    )
    outside = "--- a/setup.cfg\n+++ b/setup.cfg\n@@ -1,1 +1,1 @@\n-a\n+b\n"
    assert "outside the package" in str(find_answer_parts(top_level_only, outside, ("pkg",)))


def test_a_cut_symbol_is_named_by_a_line_only_its_piece_holds() -> None:
    first = make_chunk("pkg/core.py", "long", "def long():\n    first_piece_only_marker = 1", 1, 2)
    second = make_chunk("pkg/core.py", "long", "    second_piece_only_marker = 2", 3, 3)

    part = name_part(second, [first, second])

    assert part is not None
    assert part.contains == "second_piece_only_marker = 2"
    assert name_part(make_chunk("pkg/core.py", None, "x = 1", 1, 1), [first]) is None


def test_a_new_file_is_keyed_by_its_new_path_and_touches_no_base_chunk() -> None:
    patch = (
        "diff --git a/pkg/new.py b/pkg/new.py\nnew file mode 100644\n--- /dev/null\n"
        "+++ b/pkg/new.py\n@@ -0,0 +1,2 @@\n+def added():\n+    pass\n"
        "diff --git a/pkg/core.py b/pkg/core.py\n--- a/pkg/core.py\n+++ b/pkg/core.py\n"
        "@@ -2,1 +2,1 @@\n-    return 1\n+    return 2\n"
    )
    chunks_by_path = {
        "pkg/core.py": [make_chunk("pkg/core.py", "alpha", "def alpha():\n    return 1", 1, 2)]
    }

    assert list(split_patch_by_file(patch)) == ["pkg/new.py", "pkg/core.py"]
    answer = find_answer_parts(chunks_by_path, patch, ("pkg",))
    assert answer == (name_part(chunks_by_path["pkg/core.py"][0], chunks_by_path["pkg/core.py"]),)


# --- choosing the tasks ---------------------------------------------------------------------

FUNCTION_COUNT = 4


def make_task(
    repository: str, number: int, touched_functions: int, outside: bool = False
) -> dict[str, Any]:
    """Return a fake task whose gold patch changes the first touched_functions functions."""
    hunks = "".join(
        f"@@ -{index * 2 + 2},1 +{index * 2 + 2},1 @@\n-    return {index}\n+    return -{index}\n"
        for index in range(touched_functions)
    )
    path = "setup.cfg" if outside else "pkg/core.py"
    return {
        "repo": repository,
        "instance_id": f"{repository.replace('/', '__')}-{number}",
        "base_commit": f"commit{number}",
        "created_at": f"2020-01-{number:02d}",
        "patch": f"--- a/{path}\n+++ b/{path}\n{hunks}",
        "problem_statement": f"issue {number}",
    }


def fake_pool(_repository: str, _commit: str) -> dict[str, list[CodeChunk]]:
    """Return one file of FUNCTION_COUNT two-line functions, the same at every commit."""
    return {
        "pkg/core.py": [
            make_chunk(
                "pkg/core.py",
                f"function{index}",
                f"def function{index}():\n    return {index}",
                index * 2 + 1,
                index * 2 + 2,
            )
            for index in range(FUNCTION_COUNT)
        ]
    }


@pytest.fixture
def small_targets(monkeypatch: pytest.MonkeyPatch) -> Callable[[dict[str, int]], None]:
    """Replace the pool and the targets of the task choice with small fakes."""
    monkeypatch.setattr(swe_bench_tasks, "chunk_task_pool", fake_pool)
    monkeypatch.setattr(
        swe_bench_tasks, "PACKAGE_PATHS", {"org/one": ("pkg",), "org/two": ("pkg",)}
    )

    def set_targets(targets: dict[str, int]) -> None:
        for name, value in targets.items():
            monkeypatch.setattr(swe_bench_tasks, name, value)

    return set_targets


def pool_with_extra_chunk(repository: str, commit: str) -> dict[str, list[CodeChunk]]:
    """Return the fake pool, one chunk bigger for org/two and for commit2 of any repository."""
    chunks_by_path = fake_pool(repository, commit)
    if repository == "org/two" or commit == "commit2":
        chunks_by_path["pkg/extra.py"] = [
            make_chunk("pkg/extra.py", "extra", "def extra():\n    return None", 1, 2)
        ]
    return chunks_by_path


def test_a_pool_over_the_chunk_limit_leaves_out_its_repository_or_task(
    small_targets: Callable[[dict[str, int]], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    small_targets({"SINGLE_TARGET": 2, "MULTI_TARGET": 0, "MAX_POOL_CHUNKS": FUNCTION_COUNT})
    monkeypatch.setattr(swe_bench_tasks, "chunk_task_pool", pool_with_extra_chunk)
    rows = [make_task("org/one", number, 1) for number in range(1, 4)]
    rows += [make_task("org/two", number, 1) for number in range(4, 6)]

    selection = choose_tasks(rows, seed=1)

    # org/two is too big at its newest task, so none of its tasks is even looked at.
    assert selection.pool_sizes["org/two@commit5 (newest task)"] == FUNCTION_COUNT + 1
    assert {task.commit for task in selection.tasks} == {"commit1", "commit3"}
    assert selection.skipped == {"org__one-2": f"pool of {FUNCTION_COUNT + 1} chunks"}


def test_tasks_are_taken_in_turn_up_to_the_limit_per_repository(
    small_targets: Callable[[dict[str, int]], None],
) -> None:
    small_targets({"SINGLE_TARGET": 3, "MULTI_TARGET": 1, "MAX_PAIRS_PER_REPOSITORY": 2})
    rows = [make_task("org/one", number, 1) for number in range(1, 6)]
    rows += [make_task("org/two", number, 2) for number in range(6, 9)]

    selection = choose_tasks(rows, seed=1)

    by_repository = [task.repository for task in selection.tasks]
    assert by_repository.count("org/one") == 2
    assert by_repository.count("org/two") == 1
    assert sum(1 for task in selection.tasks if len(task.parts) > 1) == 1


def test_the_targets_stop_the_choice_and_every_skip_has_a_reason(
    small_targets: Callable[[dict[str, int]], None],
) -> None:
    small_targets({"SINGLE_TARGET": 1, "MULTI_TARGET": 1, "MAX_PAIRS_PER_REPOSITORY": 6})
    rows = [
        make_task("org/one", 1, 1),
        make_task("org/one", 2, 1),
        make_task("org/one", 3, 4),
        make_task("org/one", 4, 2),
        make_task("org/one", 5, 1, outside=True),
    ]

    selection = choose_tasks(rows, seed=3)

    assert len(selection.tasks) == 2
    assert {len(task.parts) for task in selection.tasks} == {1, 2}
    reasons = set(selection.skipped.values())
    assert reasons <= {
        "single-chunk target already met",
        f"patch touches 4 chunks, more than {swe_bench_tasks.MAX_PARTS}",
        "patch changes setup.cfg, outside the package",
    }
    assert len(selection.tasks) + len(selection.skipped) <= len(rows)


def test_the_same_seed_chooses_the_same_tasks_and_another_seed_may_not(
    small_targets: Callable[[dict[str, int]], None],
) -> None:
    small_targets({"SINGLE_TARGET": 2, "MULTI_TARGET": 0, "MAX_PAIRS_PER_REPOSITORY": 6})
    rows = [make_task("org/one", number, 1) for number in range(1, 10)]

    first = [task.instance_id for task in choose_tasks(rows, seed=5).tasks]
    second = [task.instance_id for task in choose_tasks(rows, seed=5).tasks]
    others = {
        tuple(task.instance_id for task in choose_tasks(rows, seed=seed).tasks)
        for seed in range(6, 12)
    }

    assert first == second
    assert len(others) > 1


def test_the_download_stops_when_the_dataset_moved_past_the_pinned_revision(tmp_path: Path) -> None:
    requested: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, json={"sha": "another-revision"})

    with pytest.raises(SystemExit, match=f"not the pinned {DATASET_REVISION}"):
        download_tasks(tmp_path / "tasks.json", transport=httpx.MockTransport(answer))

    assert len(requested) == 1
    assert not (tmp_path / "tasks.json").exists()


def test_saved_tasks_are_read_without_the_network(tmp_path: Path) -> None:
    path = tmp_path / "tasks.json"
    path.write_text(json.dumps([{"instance_id": "x"}]), encoding="utf-8")

    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"no request expected, got {request.url}")

    assert download_tasks(path, transport=httpx.MockTransport(refuse)) == [{"instance_id": "x"}]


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
                "quote_en": "the issue",
            }
        ],
        {"org/repo": {"package_paths": ["pkg"], "licence": "MIT"}},
    )

    item = read_gate_items(path)[0]

    assert (item.repository, item.commit) == ("org/repo", "abc")
    assert item.parts == (ChunkReference("pkg/core.py", "alpha", "return 1"),)
    assert item.quotes == {"en": "the issue"}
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
    bm25_indexes = build_bm25_indexes(pool, "raw")
    vectors = [[1.0, 0.0], [0.0, 1.0], [1.0, 0.0]]

    dense = rank_in_codebase("dense", "T1", [1.0, 0.0], "alpha", vectors, bm25_indexes, pool)
    bm25 = rank_in_codebase("bm25", "T2", [], "alpha", [], bm25_indexes, pool)
    two_step = rank_in_codebase("two-step", "T2", [1.0, 0.0], "alpha", vectors, bm25_indexes, pool)

    # Chunk 2 matches T1's query as well as chunk 0 does, but it is in the other codebase.
    assert dense == [0, 1]
    assert bm25 == [2, 1]
    assert sorted(two_step) == [1, 2]


def test_bm25_word_weights_come_from_each_codebase_alone() -> None:
    pool, _items = build_two_codebase_pool()

    indexes = build_bm25_indexes(pool, "raw")

    assert set(indexes) == {"one@1", "two@2"}


def test_a_part_whose_file_is_not_in_its_codebase_is_refused() -> None:
    chunks_by_codebase = {"one@1": {"pkg/a.py": [make_chunk("pkg/a.py", "alpha", "x", 1, 1)]}}
    item = make_item("T1", [ChunkReference("pkg/b.py", "alpha")])

    with pytest.raises(ValueError, match="pkg/b.py is not in its codebase"):
        build_codebase_pool(chunks_by_codebase, {"T1": "one@1"}, [item])


def test_a_run_over_codebases_scores_each_item_in_its_own_pool(tmp_path: Path) -> None:
    pool, items = build_two_codebase_pool()
    embedder = KeywordEmbedder(["alpha", "beta"])
    source = ModelSource("keyword-model", "rev", embedder, embedder, is_remote=False)
    settings = RunSettings(["raw"], ["dense", "bm25", "hybrid", "two-step"], cache_dir=tmp_path)

    results = run_setups(["keyword-model"], items, pool, settings, open_model=lambda _n: source)
    report = format_report(results, pool, "cpu", datetime(2026, 12, 11, tzinfo=UTC))

    assert results.errors == {}
    assert {row.method for row in results.rows} == {"dense", "bm25", "hybrid", "two-step"}
    # Each pool holds two chunks, so no place can be worse than 2.
    assert all(max(row.scores.single_places.values()) <= 2 for row in results.rows)
    assert "code: 2 codebases" in report


# --- set (a) itself -----------------------------------------------------------------------


def test_set_a_is_frozen_and_follows_its_rules() -> None:
    items = read_gate_items(HELDOUT_A_PATH)
    specs = read_repository_specs(HELDOUT_A_PATH)
    description = json.loads(HELDOUT_A_PATH.read_text(encoding="utf-8"))["description"]

    assert "FROZEN on 2026-12-11" in description
    assert len(items) == 25
    assert sum(1 for item in items if item.is_multi_chunk) == 4
    assert len({item.repository for item in items}) >= 4
    for repository in {item.repository for item in items}:
        assert sum(1 for item in items if item.repository == repository) <= 6
        assert repository in specs
    for item in items:
        assert item.quotes["en"]
        assert len(item.parts) <= 3


def looks_like_code_name(name: str) -> bool:
    """Say whether a name reads as code (an underscore or an inner capital), not as a plain word."""
    return "_" in name or any(letter.isupper() for letter in name[1:])


def test_set_a_requirements_name_no_symbol_of_their_answer() -> None:
    # A plain-word name such as "request" or "where" may appear as a word; a code name may not.
    for item in read_gate_items(HELDOUT_A_PATH):
        for part in item.parts:
            assert part.symbol is not None
            names = [part.symbol, *part.symbol.split(".")]
            code_names = [name for name in names if looks_like_code_name(name)]
            for language, text in item.texts.items():
                for name in code_names:
                    assert name.strip("_") not in text, (item.item_id, language, name)


def has_all_set_a_checkouts() -> bool:
    """Say whether every repository and commit of set (a) is on disk.

    The test must never touch the network: the clones hold no file contents (blob:none), so
    checking out a missing commit would fetch its files from GitHub.
    """
    has_clones = all(
        (REPOSITORIES_DIR / repository.split("/")[1]).is_dir()
        for repository in read_repository_specs(HELDOUT_A_PATH)
    )
    has_commits = all(
        find_commit_folder(item.repository, item.commit).is_dir()
        for item in read_gate_items(HELDOUT_A_PATH)
        if item.repository is not None and item.commit is not None
    )
    return has_clones and has_commits


@pytest.mark.skipif(
    not has_all_set_a_checkouts(),
    reason="held-out clones or commits not checked out (data/heldout_repos)",
)
def test_every_part_of_set_a_resolves_to_one_chunk_of_its_pool() -> None:
    items = read_gate_items(HELDOUT_A_PATH)

    pool = build_pool_for_pairs(items, HELDOUT_A_PATH)

    assert set(pool.part_indexes) == {item.item_id for item in items}
    for item in items:
        assert len(set(pool.part_indexes[item.item_id])) == len(item.parts)
        own_indexes = set(pool.indexes_by_codebase[pool.codebase_by_item[item.item_id]])
        assert set(pool.part_indexes[item.item_id]) <= own_indexes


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
