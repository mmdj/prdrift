"""Pick the SWE-bench Verified tasks of held-out set (a) by a fixed rule, and find their answers.

Run from the repo root (downloads the task list and clones the repositories on the first run):
    uv run python -m experiments.swe_bench_tasks

Held-out set (a) of the retrieval gate (experiments/retrieval_gate_method.md, stage 2; DRIFT-87)
asks whether a retrieval method finds the code that an issue of another project is about. The
tasks are chosen by a rule written before any of them is read, so nobody picks convenient ones:

- the task list is SWE-bench Verified (MIT licence), read through the Hugging Face
  datasets-server JSON API; that API serves only the current version, so the download stops when
  the dataset is no longer at DATASET_REVISION;
- a repository is a candidate when its package (tests and vendored third-party folders left out)
  cuts into at most MAX_POOL_CHUNKS chunks at the base commit of its newest task: the pool stays
  comparable with the dev pool (809 chunks) and embeds in minutes on a CPU;
- the tasks of each candidate are shuffled with SEED; the tasks are then taken in turn, one per
  repository in alphabetical order, at most MAX_PAIRS_PER_REPOSITORY per repository, until there
  are SINGLE_TARGET single-chunk and MULTI_TARGET multi-chunk tasks;
- the implementing chunks of a task are the chunks of its base commit that the gold patch changes
  (removed lines, and the line before each insertion). A task is skipped when the patch touches
  no function or method, more than MAX_PARTS chunks, a file outside the package, or a chunk that
  a symbol name cannot pick out; top-level chunks (imports) are left out when a function is also
  touched.

The script writes two files to data/heldout_a/ (git-ignored): issues.md, the issue texts the
requirements are written from, and answer_key.json, the chunks of each task. The requirements are
written from issues.md before answer_key.json is opened. The clones go to data/heldout_repos/;
the script only reads their files and runs nothing from them.
"""

import argparse
import json
import logging
import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from experiments.codebase_pool import Codebase, chunk_codebase, count_chunks, is_package_file
from prdrift import config
from prdrift.domain.code_chunks import CodeChunk

logger = logging.getLogger(__name__)

DATASET = "princeton-nlp/SWE-bench_Verified"
DATASET_REVISION = "c104f840cc67f8b6eec6f759ebc8b2693d585d4a"
ROWS_URL = "https://datasets-server.huggingface.co/rows"
DATASET_INFO_URL = f"https://huggingface.co/api/datasets/{DATASET}"
ROWS_PER_REQUEST = 100
TASK_COUNT = 500
OUTPUT_DIR = config.DATA_DIR / "heldout_a"
TASKS_PATH = OUTPUT_DIR / "swe_bench_verified.json"

# The folders (or single files) of each repository that hold its package, over its history.
PACKAGE_PATHS = {
    "mwaskom/seaborn": ("seaborn",),
    "pallets/flask": ("flask", "src/flask"),
    "psf/requests": ("requests", "src/requests"),
    "pydata/xarray": ("xarray",),
    "pylint-dev/pylint": ("pylint",),
    "pytest-dev/pytest": ("src", "_pytest", "pytest.py"),
    "sphinx-doc/sphinx": ("sphinx",),
}
MAX_POOL_CHUNKS = 5_000
MAX_PAIRS_PER_REPOSITORY = 6
SINGLE_TARGET = 20
MULTI_TARGET = 5
MAX_PARTS = 3
SEED = 87


@dataclass(frozen=True)
class AnswerPart:
    """One implementing chunk: its file, symbol and, when the symbol is cut into pieces, a line."""

    path: str
    symbol: str
    contains: str | None = None


@dataclass(frozen=True)
class ChosenTask:
    """A task of the set, with its pool size and the chunks its gold patch changes."""

    instance_id: str
    repository: str
    commit: str
    pool_chunk_count: int
    parts: tuple[AnswerPart, ...]
    issue_text: str


@dataclass
class Selection:
    """The chosen tasks, and why every other task that was looked at was skipped."""

    tasks: list[ChosenTask] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)
    pool_sizes: dict[str, int] = field(default_factory=dict)


def check_dataset_revision(client: httpx.Client) -> None:
    """Stop when the dataset on Hugging Face is not the pinned revision.

    The datasets-server API serves only the current version and ignores a revision, so the rows
    match DATASET_REVISION only while the dataset has not changed; a new version would quietly
    choose other tasks.
    """
    response = client.get(DATASET_INFO_URL)
    response.raise_for_status()
    live_revision = response.json()["sha"]
    if live_revision != DATASET_REVISION:
        raise SystemExit(
            f"{DATASET} is now at revision {live_revision}, not the pinned {DATASET_REVISION}: "
            "the rows would choose other tasks"
        )


def download_tasks(
    path: Path = TASKS_PATH, transport: httpx.BaseTransport | None = None
) -> list[dict[str, Any]]:
    """Return the task rows; read once from the datasets-server API and saved.

    transport replaces the network in tests.
    """
    if path.is_file():
        rows: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
        return rows
    rows = []
    with httpx.Client(timeout=60, transport=transport) as client:
        check_dataset_revision(client)
        for offset in range(0, TASK_COUNT, ROWS_PER_REQUEST):
            response = client.get(
                ROWS_URL,
                params={
                    "dataset": DATASET,
                    "config": "default",
                    "split": "test",
                    "offset": offset,
                    "length": ROWS_PER_REQUEST,
                },
            )
            response.raise_for_status()
            rows.extend(stored["row"] for stored in response.json()["rows"])
    if len(rows) != TASK_COUNT:
        raise ValueError(f"expected {TASK_COUNT} tasks, got {len(rows)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows), encoding="utf-8")
    return rows


def chunk_task_pool(repository: str, commit: str) -> dict[str, list[CodeChunk]]:
    """Return the chunks of a repository's package at one commit."""
    return chunk_codebase(Codebase(repository, commit, PACKAGE_PATHS[repository]))


def split_patch_by_file(patch: str) -> dict[str, str]:
    """Return the section of a unified diff for each file it changes, by the old path.

    A new file has no old path ("--- /dev/null"), so it is keyed by its new path; its section
    touches no base-version chunk, since the base version has no such file.
    """
    sections: dict[str, list[str]] = {}
    current_lines: list[str] | None = None
    is_new_file = False
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            current_lines = None
            is_new_file = False
        elif line.startswith("--- ") and current_lines is None and not is_new_file:
            old_path = line[4:].strip()
            if old_path == "/dev/null":
                is_new_file = True
                continue
            current_lines = sections.setdefault(old_path.removeprefix("a/"), [])
        elif line.startswith("+++ ") and is_new_file and current_lines is None:
            new_path = line[4:].strip().removeprefix("b/")
            current_lines = sections.setdefault(new_path, [])
        elif current_lines is not None:
            current_lines.append(line)
    return {path: "\n".join(lines) for path, lines in sections.items()}


def is_behaviour_line(code: str) -> bool:
    """Say whether a changed line can change behaviour: not blank, not an import.

    A fix that moves an import out of a function changes that function's text but not what it
    does, so such a function is not one of the chunks the requirement lives in.
    """
    stripped = code.strip()
    if not stripped:
        return False
    return not stripped.startswith(("import ", "from "))


def find_base_lines(file_patch: str) -> set[int]:
    """Return the base-version lines a patch changes: removed lines and the line before an insertion.

    Blank and import lines are left out (is_behaviour_line).
    """
    changed_lines: set[int] = set()
    old_line: int | None = None
    for line in file_patch.splitlines():
        if line.startswith("@@"):
            # "@@ -12,7 +12,8 @@": the hunk starts at line 12 of the base file.
            old_start = line.split()[1].lstrip("-").split(",")[0]
            old_line = int(old_start)
        elif old_line is None or line.startswith("+++"):
            continue
        elif line.startswith("-"):
            if is_behaviour_line(line[1:]):
                changed_lines.add(old_line)
            old_line += 1
        elif line.startswith("+"):
            # An insertion belongs to the code it follows; at the top of a file, to line 1.
            if is_behaviour_line(line[1:]):
                changed_lines.add(max(old_line - 1, 1))
        else:
            old_line += 1
    return changed_lines


def find_answer_parts(
    chunks_by_path: dict[str, list[CodeChunk]], patch: str, package_paths: Sequence[str]
) -> tuple[AnswerPart, ...] | str:
    """Return the chunks a gold patch changes, or why the task cannot be a pair."""
    touched: list[CodeChunk] = []
    for path, file_patch in split_patch_by_file(patch).items():
        if not is_package_file(path, package_paths):
            return f"patch changes {path}, outside the package"
        lines = find_base_lines(file_patch)
        touched.extend(
            chunk
            for chunk in chunks_by_path.get(path, [])
            if any(chunk.start_line <= line <= chunk.end_line for line in lines)
        )
    function_chunks = [chunk for chunk in touched if chunk.symbol_name is not None]
    if not function_chunks:
        return "patch touches no function or method"
    distinct_chunks = list(dict.fromkeys(function_chunks))
    if len(distinct_chunks) > MAX_PARTS:
        return f"patch touches {len(distinct_chunks)} chunks, more than {MAX_PARTS}"
    parts = []
    for chunk in distinct_chunks:
        part = name_part(chunk, chunks_by_path[chunk.path])
        if part is None:
            return f"chunk {chunk.path}:{chunk.symbol_name} cannot be named uniquely"
        parts.append(part)
    return tuple(parts)


def name_part(chunk: CodeChunk, file_chunks: Sequence[CodeChunk]) -> AnswerPart | None:
    """Return the name of a chunk; a cut symbol also gets a line only that piece holds."""
    symbol = chunk.symbol_name
    if symbol is None:
        return None
    same_symbol = [other for other in file_chunks if other.symbol_name == symbol]
    if len(same_symbol) == 1:
        return AnswerPart(chunk.path, symbol)
    for line in chunk.text.splitlines():
        stripped = line.strip()
        if len(stripped) >= 20 and all(
            stripped not in other.text for other in same_symbol if other != chunk
        ):
            return AnswerPart(chunk.path, symbol, stripped)
    return None


def list_candidate_repositories(rows: Sequence[dict[str, Any]], selection: Selection) -> list[str]:
    """Return the repositories whose package at their newest task fits MAX_POOL_CHUNKS."""
    candidates = []
    for repository in sorted(PACKAGE_PATHS):
        tasks = [row for row in rows if row["repo"] == repository]
        if not tasks:
            continue
        newest = max(tasks, key=lambda row: row["created_at"])
        pool = chunk_task_pool(repository, newest["base_commit"])
        chunk_count = count_chunks(pool)
        selection.pool_sizes[f"{repository}@{newest['base_commit'][:12]} (newest task)"] = (
            chunk_count
        )
        if chunk_count <= MAX_POOL_CHUNKS:
            candidates.append(repository)
        else:
            logger.info("%s left out: %d chunks at its newest task", repository, chunk_count)
    return candidates


def choose_tasks(rows: Sequence[dict[str, Any]], seed: int = SEED) -> Selection:
    """Take tasks in turn from each candidate repository, in seeded order, until the targets are met."""
    selection = Selection()
    queues: dict[str, list[dict[str, Any]]] = {}
    for repository in list_candidate_repositories(rows, selection):
        tasks = sorted(
            (row for row in rows if row["repo"] == repository), key=lambda row: row["instance_id"]
        )
        random.Random(f"{seed}-{repository}").shuffle(tasks)
        queues[repository] = tasks
    taken_by_repository = dict.fromkeys(queues, 0)
    single_count = 0
    multi_count = 0
    while single_count < SINGLE_TARGET or multi_count < MULTI_TARGET:
        progressed = False
        for repository, queue in queues.items():
            if taken_by_repository[repository] >= MAX_PAIRS_PER_REPOSITORY:
                continue
            while queue:
                row = queue.pop(0)
                chunks_by_path = chunk_task_pool(repository, row["base_commit"])
                pool_size = count_chunks(chunks_by_path)
                answer = find_answer_parts(chunks_by_path, row["patch"], PACKAGE_PATHS[repository])
                if isinstance(answer, str):
                    selection.skipped[row["instance_id"]] = answer
                    continue
                if pool_size > MAX_POOL_CHUNKS:
                    selection.skipped[row["instance_id"]] = f"pool of {pool_size} chunks"
                    continue
                is_multi = len(answer) > 1
                if is_multi and multi_count >= MULTI_TARGET:
                    selection.skipped[row["instance_id"]] = "multi-chunk target already met"
                    continue
                if not is_multi and single_count >= SINGLE_TARGET:
                    selection.skipped[row["instance_id"]] = "single-chunk target already met"
                    continue
                selection.tasks.append(
                    ChosenTask(
                        row["instance_id"],
                        repository,
                        row["base_commit"],
                        pool_size,
                        answer,
                        row["problem_statement"],
                    )
                )
                taken_by_repository[repository] += 1
                if is_multi:
                    multi_count += 1
                else:
                    single_count += 1
                progressed = True
                break
        if not progressed:
            logger.warning(
                "Ran out of tasks: %d single-chunk and %d multi-chunk", single_count, multi_count
            )
            break
    return selection


def format_issues(tasks: Sequence[ChosenTask]) -> str:
    """Return the issue texts of the chosen tasks, the only input for writing the requirements."""
    sections = [f"## {task.instance_id}\n\n{task.issue_text.strip()}\n" for task in tasks]
    return "# Issues of held-out set (a)\n\n" + "\n".join(sections)


def format_answer_key(selection: Selection, seed: int) -> str:
    """Return the chosen tasks with their pools and implementing chunks, and the skip reasons."""
    document = {
        "dataset": DATASET,
        "dataset_revision": DATASET_REVISION,
        "seed": seed,
        "pool_sizes": selection.pool_sizes,
        "tasks": [
            {
                "instance_id": task.instance_id,
                "repository": task.repository,
                "commit": task.commit,
                "pool_chunk_count": task.pool_chunk_count,
                "parts": [
                    {key: value for key, value in vars(part).items() if value is not None}
                    for part in task.parts
                ],
            }
            for task in selection.tasks
        ],
        "skipped": selection.skipped,
    }
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def main() -> None:
    """Choose the tasks and write the issue texts and the answer key."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seed", type=int, default=SEED)
    arguments = parser.parse_args()
    config.configure_logging()
    logging.getLogger("experiments").setLevel(config.LOG_LEVEL)
    selection = choose_tasks(download_tasks(), arguments.seed)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / "issues.md").write_text(format_issues(selection.tasks), encoding="utf-8")
    (OUTPUT_DIR / "answer_key.json").write_text(
        format_answer_key(selection, arguments.seed), encoding="utf-8"
    )
    single_count = sum(1 for task in selection.tasks if len(task.parts) == 1)
    print(
        f"{len(selection.tasks)} tasks ({single_count} single-chunk, "
        f"{len(selection.tasks) - single_count} multi-chunk), {len(selection.skipped)} skipped; "
        f"written to {OUTPUT_DIR}"
    )


if __name__ == "__main__":
    main()
