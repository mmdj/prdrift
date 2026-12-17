"""Miss-cost test: what a retrieval miss costs in false MISSING statuses (gate step 0 of PRD F-10).

Run from the repo root:
    uv run python -m experiments.miss_cost --dry-run
    uv run --env-file .env python -m experiments.miss_cost --allowed-false-alarms 0.05 \
        --required-gap-share 0.8
    uv run python -m experiments.miss_cost --dry-run \
        --pairs experiments/data/heldout_b_slova_pairs.json
    uv run python -m experiments.miss_cost --dry-run --chunks-shown 20
    uv run python -m experiments.miss_cost --dry-run --chunks-shown 20 \
        --ranking experiments/results/search_ranking_{model}__{pairs}.json

When retrieval misses the chunk that implements a requirement, the check model sees code on the
same topic without the feature. That input looks like a requirement that is really not built, so
one model habit decides both how often a miss becomes a false MISSING and how often a real gap is
caught. This script measures that habit with no embedding model at all: the chunks shown are
chosen by file, so the recall threshold it gives cannot be tuned to a recall result.

Runs, one check_pr call per requirement and language, five chunks shown as new files (--chunks-shown
changes the five; the other chunks of each run grow with it):
- hit run (positives): the implementing chunk and four other chunks of its file;
- miss run (positives): five other chunks of the file, the implementing chunk left out;
- negative run (negatives): five chunks of the home file of a requirement that is not built;
- multi-chunk hit run: every chunk of a requirement that lives in two to five chunks;
- partial run: half of those chunks (at least one), the other places taken by neighbouring code.
A file with fewer chunks is topped up with random chunks of other files of the same codebase, and
marked. The other chunks that count as the same part ("also_contains", the other half of a split
function) are never shown as neighbours, so a miss stays a miss. The two
multi-chunk runs show what the model does with half of an implementation; they are reported apart
and do not enter r_min, whose formula knows only "the chunk is there" or "it is not".

With --ranking (a file of search_ranking.py) every call shows the top chunks of a real search
instead, in shuffled order as before, so only the choice of chunks differs. A requirement whose
chunks are all among them is a hit run, one with some of its parts a partial run; one with none is
a search miss: it is named in the report and not asked, because the model is not to blame. There is
no miss run then, so a_miss and r_min are n/a.

The owner gives two numbers before the run: B, the extra false alarms retrieval may add per
requirement, and D, the minimum share of real gaps the check must catch. The threshold is
r_min = 1 - B / (a_miss - a_hit), rounded up to 0.05, never below 0.6.

The chunks of this repository's pairs come from the code of one fixed commit (SOURCE_COMMIT), not
the working tree. A held-out pairs file (--pairs) names each pair's own codebase, a
frozen copy of another project; codebase_pool.py cuts it, as for code_retrieval.py. Every
answer is saved in experiments/results/miss_cost_answers.jsonl, keyed by what the call
showed. A rerun takes saved answers and calls the model only for the rest, so a run that stops at
the free daily quota of the provider goes on the next day; the report is written once every call
has an answer.
"""

import argparse
import io
import json
import logging
import math
import random
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from experiments.codebase_pool import Codebase, chunk_frozen_copy, make_codebase
from experiments.json_lines import append_json_line, read_json_lines
from prdrift import config
from prdrift.adapters.llm.factory import DEFAULT_MODELS, make_llm_client
from prdrift.adapters.retrieval.tree_sitter_chunker import chunk_source_file
from prdrift.application.accounting import LEDGER_FILE_NAME, JsonLinesLedger, LedgerEntry
from prdrift.application.check_pr import GATE_REASON_PREFIX, PROMPT_VERSION, check_pr
from prdrift.application.llm_client import LLMClient, LLMProviderError
from prdrift.application.prompt_loader import get_prompt_path
from prdrift.domain.code_chunks import CodeChunk
from prdrift.domain.diff import parse_unified_diff
from prdrift.domain.models import Requirement
from prdrift.domain.requirements import validate_stored_requirement
from prdrift.domain.snapshot import compute_sha256
from prdrift.domain.status_rules import MODEL_NOT_IN_THIS_PR_REASON_PREFIX

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[1]
PAIRS_PATH = REPO_ROOT / "experiments" / "data" / "code_retrieval_pairs.json"
RESULTS_DIR = REPO_ROOT / "experiments" / "results"
ANSWERS_PATH = RESULTS_DIR / "miss_cost_answers.jsonl"
# The repository the chunks come from: the product code, as a PR of this repository would show it.
SOURCE_ROOT = REPO_ROOT / "src" / "prdrift"
# The commit whose code the chunks come from. Fixed, so new commits during a run that spans days
# do not change what the model is shown and do not void the saved answers.
SOURCE_COMMIT = "ba6755a"
LANGUAGES = ("en", "he")
# How many chunks one call shows by default: the k of a retrieval that keeps its top 5.
CHUNKS_SHOWN = 5
# Fixed, so the same pairs file always shows the model the same chunks in the same order.
DEFAULT_SEED = 49
# Below this recall most requirements are checked on unrelated code, whatever the numbers say.
RECALL_FLOOR = 0.6
THRESHOLD_STEP = 0.05
# Inputs of the miss run and the negative run look alike; a bigger gap means the data needs a look.
CONSISTENCY_LIMIT = 0.3
FALSE_ALARM_STATUSES = ("MISSING", "CONTRADICTED")
# Cloudflare's answer when the free daily allocation is used up: no retry helps until 00:00 UTC.
DAILY_QUOTA_MARK = "daily free allocation"

# What names a chunk in a ranking file: its file, its symbol and the SHA-256 of its text.
ChunkName = tuple[str, str | None, str]

RunName = Literal["hit", "miss", "negative", "multi_hit", "partial"]


@dataclass(frozen=True)
class ChunkReference:
    """Names one chunk: its file, its symbol and, for a cut chunk, a line only that piece holds."""

    path: str
    # None for top-level code, which has no symbol.
    symbol: str | None
    # Needed when several chunks share the symbol: a long function cut into pieces, or the
    # top-level code of a file.
    contains: str | None = None
    # Lines that name other chunks of the same file and symbol that count as this same part: a
    # function split between two overlapping windows is found in either of them.
    also_contains: tuple[str, ...] = ()


@dataclass(frozen=True)
class GateItem:
    """One requirement of the pairs file, in both languages."""

    item_id: str
    is_negative: bool
    # The home file: where the neighbouring code comes from (the first part of a positive).
    path: str
    # The chunks that implement a positive, one or more; empty for a negative.
    parts: tuple[ChunkReference, ...]
    texts: dict[str, str]
    # A diff whose new file is the home file (cases/case2.diff); None for a file of SOURCE_ROOT.
    from_diff: str | None = None
    # For a pair of another project (a held-out set): the project and the frozen version whose
    # code holds its chunks; None for a pair of this repository.
    repository: str | None = None
    commit: str | None = None

    @property
    def is_multi_chunk(self) -> bool:
        """Say whether the requirement lives in more than one chunk."""
        return len(self.parts) > 1


@dataclass(frozen=True)
class CallInput:
    """What one check_pr call shows: one requirement and its chunks (five by default)."""

    item_id: str
    language: str
    run_name: RunName
    requirement_text: str
    chunks: tuple[CodeChunk, ...]
    # How many chunks came from other files because the file had too few.
    topped_up_count: int


@dataclass
class CallResult:
    """The status one call gave, or the error that stopped it."""

    call_input: CallInput
    status: str | None = None
    reason: str = ""
    # True when the check_pr gate changed the model's status (an unproven quote, NOT_IN_THIS_PR).
    is_gate_changed: bool = False
    error: str | None = None


@dataclass(frozen=True)
class SearchRanking:
    """What a code search returned for every requirement, read from a ranking file."""

    model_name: str
    # How many chunks the file keeps per requirement.
    depth: int
    # Item id -> language -> the chunks, nearest first.
    rankings: dict[str, dict[str, list[ChunkName]]]


class DailyQuotaError(Exception):
    """The provider's free daily quota is used up: the run stops and goes on another day."""


@dataclass
class LanguageNumbers:
    """The miss-cost numbers of one language."""

    language: str
    a_hit: float | None
    a_miss: float | None
    d_neg: float | None
    r_min: float | None
    hit_count: int
    miss_count: int
    negative_count: int
    negative_statuses: dict[str, int] = field(default_factory=dict)
    # Requirements that live in several chunks: all of them shown, or only one.
    a_multi_hit: float | None = None
    a_partial: float | None = None
    multi_hit_count: int = 0
    partial_count: int = 0


def read_chunk_reference(stored: dict[str, Any]) -> ChunkReference:
    """Return one stored chunk name: path, symbol, and the lines of its piece and its alternatives."""
    return ChunkReference(
        stored["path"],
        stored.get("symbol"),
        stored.get("contains"),
        tuple(stored.get("also_contains", ())),
    )


def read_parts(stored_item: dict[str, Any]) -> tuple[ChunkReference, ...]:
    """Return the implementing chunks of one stored item; fail fast on a positive without one.

    A single-chunk positive gives "path" and "symbol" (and "contains" when its symbol is cut into
    pieces; only "contains" for a window, which has no symbol); a multi-chunk one gives "parts", a
    list of two or more {"path", "symbol", "contains"}; a negative gives neither. Any of them may
    add "also_contains": lines of other chunks that count as the same part.
    """
    item_id = stored_item["id"]
    if stored_item.get("negative", False):
        return ()
    if "parts" in stored_item:
        parts = tuple(read_chunk_reference(part) for part in stored_item["parts"])
        if len(parts) < 2:
            raise ValueError(f"{item_id}: a parts list needs two or more chunks")
        return parts
    # A window of a file the chunker cannot parse has no symbol: its line "contains" names it.
    if not stored_item.get("symbol") and not stored_item.get("contains"):
        raise ValueError(f"positive {item_id} names no symbol and no line it contains")
    return (read_chunk_reference(stored_item),)


def read_gate_items(path: Path = PAIRS_PATH) -> list[GateItem]:
    """Read the pairs file; fail fast on a missing language or a positive without a chunk."""
    data = json.loads(path.read_text(encoding="utf-8"))
    items = []
    for stored_item in data["items"]:
        missing_languages = [language for language in LANGUAGES if not stored_item.get(language)]
        if missing_languages:
            raise ValueError(f"{stored_item['id']} has no text in {', '.join(missing_languages)}")
        parts = read_parts(stored_item)
        if parts:
            home_path = parts[0].path
        else:
            home_path = stored_item["path"]
        items.append(
            GateItem(
                item_id=stored_item["id"],
                is_negative=bool(stored_item.get("negative", False)),
                path=home_path,
                parts=parts,
                texts={language: stored_item[language] for language in LANGUAGES},
                from_diff=stored_item.get("from_diff"),
                repository=stored_item.get("repository"),
                commit=stored_item.get("commit"),
            )
        )
    has_repository = [item.repository is not None for item in items]
    if any(has_repository) and not all(has_repository):
        raise ValueError(f"{path}: either every pair names its repository or none does")
    for item in items:
        if (item.repository is None) != (item.commit is None):
            raise ValueError(
                f"{item.item_id}: a repository needs a commit, and a commit a repository"
            )
    return items


def read_repository_specs(path: Path = PAIRS_PATH) -> dict[str, dict[str, Any]]:
    """Return how each codebase of a held-out pairs file is found (the folder of its copy)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    specs: dict[str, dict[str, Any]] = data.get("repositories", {})
    return specs


def read_new_file_text(diff_path: Path, file_path: str) -> str:
    """Return the text of a file after the change in a one-file diff that shows the whole file."""
    diff_text = diff_path.read_text(encoding="utf-8")
    changed_paths = [changed_file.path for changed_file in parse_unified_diff(diff_text)]
    if changed_paths != [file_path]:
        raise ValueError(f"{diff_path} must change only {file_path}, it changes {changed_paths}")
    # The cases diffs have one hunk that covers the whole file: its context and added lines are
    # the file after the change.
    hunk_text = diff_text[diff_text.index("\n@@") + 1 :]
    lines = [line[1:] for line in hunk_text.splitlines()[1:] if line.startswith((" ", "+"))]
    return "\n".join(lines)


def chunk_repository_at_commit(commit: str) -> dict[str, list[CodeChunk]]:
    """Return the chunks of every Python file under src/prdrift as it was in one git commit."""
    source_folder = SOURCE_ROOT.relative_to(REPO_ROOT).as_posix()
    file_list = run_git(["ls-tree", "-r", "--name-only", commit, source_folder])
    chunks_by_path: dict[str, list[CodeChunk]] = {}
    for relative_path in sorted(file_list.splitlines()):
        if not relative_path.endswith(".py"):
            continue
        chunks = chunk_source_file(relative_path, run_git(["show", f"{commit}:{relative_path}"]))
        if chunks:
            chunks_by_path[relative_path] = chunks
    return chunks_by_path


def has_commit(commit: str) -> bool:
    """Say whether the commit is in this clone; a shallow CI checkout holds only the last one."""
    completed = subprocess.run(
        ["git", "cat-file", "-e", f"{commit}^{{commit}}"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=False,
    )
    return completed.returncode == 0


def run_git(arguments: list[str]) -> str:
    """Run one git command in the repository and return its output; a git error stops the run."""
    completed = subprocess.run(
        ["git", *arguments],
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
        encoding="utf-8",
    )
    return completed.stdout


def chunk_item_codebases(
    items: list[GateItem], pairs_path: Path, source_commit: str = SOURCE_COMMIT
) -> tuple[dict[str, dict[str, list[CodeChunk]]], dict[str, str]]:
    """Return the chunks of every codebase the items name, and the codebase name of each item.

    This repository's pairs name no repository: they share one codebase, src/prdrift at
    source_commit with the home files of their diffs. A held-out pair names its repository and
    commit, and the pairs file says how that codebase is found (the folder of its frozen copy).
    """
    if all(item.repository is None for item in items):
        codebase_name = f"prdrift@{source_commit}"
        chunks_by_path = add_diff_files(chunk_repository_at_commit(source_commit), items)
        return {codebase_name: chunks_by_path}, {item.item_id: codebase_name for item in items}
    specs = read_repository_specs(pairs_path)
    codebases: dict[str, Codebase] = {}
    codebase_by_item: dict[str, str] = {}
    for item in items:
        if item.repository is None or item.commit is None:
            raise ValueError(f"{item.item_id} names no repository and commit")
        if item.repository not in specs:
            raise ValueError(f"{item.item_id}: {item.repository} is not described in the file")
        codebase = make_codebase(item.repository, item.commit, specs[item.repository])
        codebases[codebase.name] = codebase
        codebase_by_item[item.item_id] = codebase.name
    chunks_by_codebase = {name: chunk_frozen_copy(codebase) for name, codebase in codebases.items()}
    return chunks_by_codebase, codebase_by_item


def add_diff_files(
    chunks_by_path: dict[str, list[CodeChunk]], items: list[GateItem]
) -> dict[str, list[CodeChunk]]:
    """Return the chunks with the home files that live in a diff, such as cases/case2.diff."""
    all_chunks = dict(chunks_by_path)
    for item in items:
        if item.from_diff is not None:
            text = read_new_file_text(REPO_ROOT / item.from_diff, item.path)
            all_chunks[item.path] = chunk_source_file(item.path, text)
    return all_chunks


def find_implementing_chunk(
    chunks: list[CodeChunk], item_id: str, reference: ChunkReference
) -> CodeChunk:
    """Return the one chunk the reference names; fail on none or several."""
    matching_chunks = [
        chunk
        for chunk in chunks
        if chunk.symbol_name == reference.symbol
        and (reference.contains is None or reference.contains in chunk.text)
    ]
    if len(matching_chunks) != 1:
        raise ValueError(
            f"{item_id}: {len(matching_chunks)} chunks named {reference.symbol} in "
            f"{reference.path}, expected one"
        )
    return matching_chunks[0]


def find_alternative_chunks(
    chunks: list[CodeChunk], item_id: str, reference: ChunkReference
) -> list[CodeChunk]:
    """Return the other chunks that count as the same part: one per "also_contains" line."""
    return [
        find_implementing_chunk(
            chunks, item_id, ChunkReference(reference.path, reference.symbol, line)
        )
        for line in reference.also_contains
    ]


def pick_chunks(
    own_chunks: list[CodeChunk],
    other_chunks: list[CodeChunk],
    must_show: list[CodeChunk],
    randomizer: random.Random,
    chunks_shown: int = CHUNKS_SHOWN,
) -> tuple[tuple[CodeChunk, ...], int]:
    """Return chunks_shown chunks in shuffled order and how many of them came from other files.

    must_show is always among them; the rest come from own_chunks, then from other_chunks.
    """
    picked = list(must_show)
    free_places = chunks_shown - len(picked)
    if free_places < 0:
        raise ValueError(f"{len(picked)} chunks must be shown, but a call shows {chunks_shown}")
    if free_places > len(own_chunks) + len(other_chunks):
        raise ValueError(
            f"a call shows {chunks_shown} chunks, but the codebase has only "
            f"{len(picked) + len(own_chunks) + len(other_chunks)} to choose from"
        )
    own_count = min(free_places, len(own_chunks))
    picked.extend(randomizer.sample(own_chunks, own_count))
    topped_up_count = free_places - own_count
    picked.extend(randomizer.sample(other_chunks, topped_up_count))
    randomizer.shuffle(picked)
    return tuple(picked), topped_up_count


def build_call_inputs(
    items: list[GateItem],
    chunks_by_codebase: dict[str, dict[str, list[CodeChunk]]],
    codebase_by_item: dict[str, str],
    seed: int,
    chunks_shown: int = CHUNKS_SHOWN,
) -> list[CallInput]:
    """Return the inputs of the runs for every item and language, the same for one seed.

    Every item is shown code of its own codebase only: its home file, the files of its parts, and
    top-up chunks from other files of that codebase.
    """
    randomizer = random.Random(seed)
    # Home files that live in a diff (cases/case2.diff) belong to one item, not to the codebase.
    diff_paths = {item.path for item in items if item.from_diff is not None}
    call_inputs = []
    for item in items:
        codebase_name = codebase_by_item[item.item_id]
        chunks_by_path = chunks_by_codebase[codebase_name]
        file_chunks = chunks_by_path.get(item.path)
        if not file_chunks:
            raise ValueError(f"{item.item_id}: no chunks in {item.path} of {codebase_name}")
        implementing_chunks = []
        alternative_chunks = []
        for part in item.parts:
            part_file_chunks = chunks_by_path.get(part.path, [])
            implementing_chunks.append(
                find_implementing_chunk(part_file_chunks, item.item_id, part)
            )
            alternative_chunks.extend(find_alternative_chunks(part_file_chunks, item.item_id, part))
        # Neighbouring code comes from every file that holds a part: a retrieval that finds only
        # some parts of a requirement spread over files finds code of those files around them.
        own_paths = {item.path} | {part.path for part in item.parts}
        own_chunks = [chunk for path in sorted(own_paths) for chunk in chunks_by_path[path]]
        # Top-up chunks come from other files of the same codebase, never from the diff files of
        # other items; they hold no part of this requirement, so a miss stays a miss.
        other_chunks = [
            chunk
            for path, chunks in chunks_by_path.items()
            if path not in own_paths and path not in diff_paths
            for chunk in chunks
        ]
        # A part's other half (an "also_contains" chunk) is the part itself, not a neighbour:
        # shown in a miss run, it would make the miss look found and lower the miss cost.
        part_chunks = implementing_chunks + alternative_chunks
        neighbours = [chunk for chunk in own_chunks if chunk not in part_chunks]
        plans: list[tuple[RunName, list[CodeChunk], list[CodeChunk]]]
        if item.is_negative:
            plans = [("negative", file_chunks, [])]
        elif item.is_multi_chunk:
            # Half of the parts, at least one: what a retrieval that finds some of them gives.
            shown_parts = randomizer.sample(
                implementing_chunks, max(1, len(implementing_chunks) // 2)
            )
            plans = [
                ("multi_hit", neighbours, implementing_chunks),
                ("partial", neighbours, shown_parts),
            ]
        else:
            plans = [("hit", neighbours, implementing_chunks), ("miss", neighbours, [])]
        # Chosen once per run, so both languages see the same chunks: the language is then the
        # only thing that differs between an English and a Hebrew call.
        chosen_runs = [
            (
                run_name,
                *pick_chunks(run_own_chunks, other_chunks, must_show, randomizer, chunks_shown),
            )
            for run_name, run_own_chunks, must_show in plans
        ]
        for language in LANGUAGES:
            for run_name, chunks, topped_up_count in chosen_runs:
                call_inputs.append(
                    CallInput(
                        item_id=item.item_id,
                        language=language,
                        run_name=run_name,
                        requirement_text=item.texts[language],
                        chunks=chunks,
                        topped_up_count=topped_up_count,
                    )
                )
    return call_inputs


def hash_pairs_file(path: Path) -> str:
    """Return the SHA-256 of a pairs file, the same for both line endings."""
    return compute_sha256(path.read_text(encoding="utf-8").encode("utf-8"))


def read_search_ranking(path: Path, pairs_path: Path) -> SearchRanking:
    """Return the ranking file; refuse one that was made for other pairs."""
    stored = json.loads(path.read_text(encoding="utf-8"))
    if stored["pairs_sha256"] != hash_pairs_file(pairs_path):
        raise ValueError(f"{path} was not made for {pairs_path}: run search_ranking.py again")
    rankings = {
        item_id: {
            language: [(chunk[0], chunk[1], chunk[2]) for chunk in chunks]
            for language, chunks in by_language.items()
        }
        for item_id, by_language in stored["rankings"].items()
    }
    return SearchRanking(stored["model"], stored["depth"], rankings)


def name_chunk(chunk: CodeChunk) -> ChunkName:
    """Return the name of a chunk in a ranking file."""
    return (chunk.path, chunk.symbol_name, compute_sha256(chunk.text.encode("utf-8")))


def build_ranked_call_inputs(
    items: list[GateItem],
    chunks_by_codebase: dict[str, dict[str, list[CodeChunk]]],
    codebase_by_item: dict[str, str],
    ranking: SearchRanking,
    seed: int,
    chunks_shown: int,
) -> tuple[list[CallInput], list[str]]:
    """Return one call per requirement and language with the top chunks of the search.

    The second value names the search misses ("C07 he"): requirements with none of their chunks
    among the top ones. Multi-chunk requirements come last, so a run that stops at the daily quota
    has answered the ones that decide a_hit and d_neg first.
    """
    call_inputs = []
    search_misses = []
    for item in sorted(items, key=lambda item: item.is_multi_chunk):
        chunks_by_path = chunks_by_codebase[codebase_by_item[item.item_id]]
        chunks_by_name: dict[ChunkName, CodeChunk] = {}
        for chunks in chunks_by_path.values():
            for chunk in chunks:
                chunks_by_name.setdefault(name_chunk(chunk), chunk)
        # Per part, every chunk that counts as finding it.
        accepted_by_part = [
            {
                name_chunk(chunk)
                for chunk in [
                    find_implementing_chunk(chunks_by_path[part.path], item.item_id, part),
                    *find_alternative_chunks(chunks_by_path[part.path], item.item_id, part),
                ]
            }
            for part in item.parts
        ]
        for language in LANGUAGES:
            top_names = ranking.rankings[item.item_id][language][:chunks_shown]
            unknown = [name for name in top_names if name not in chunks_by_name]
            if unknown:
                raise ValueError(
                    f"{item.item_id}: the ranking names code that is not in this codebase "
                    f"({unknown[0][0]}): run search_ranking.py again"
                )
            found_count = sum(not accepted.isdisjoint(top_names) for accepted in accepted_by_part)
            run_name: RunName
            if item.is_negative:
                run_name = "negative"
            elif found_count == 0:
                search_misses.append(f"{item.item_id} {language}")
                continue
            elif found_count < len(item.parts):
                run_name = "partial"
            elif item.is_multi_chunk:
                run_name = "multi_hit"
            else:
                run_name = "hit"
            shown_chunks = [chunks_by_name[name] for name in top_names]
            # A text seed: the order of one call does not depend on the calls before it.
            random.Random(f"{seed} {item.item_id} {language}").shuffle(shown_chunks)
            call_inputs.append(
                CallInput(
                    item_id=item.item_id,
                    language=language,
                    run_name=run_name,
                    requirement_text=item.texts[language],
                    chunks=tuple(shown_chunks),
                    topped_up_count=0,
                )
            )
    return call_inputs, search_misses


def format_chunks_as_diff(chunks: tuple[CodeChunk, ...]) -> str:
    """Return the chunks as a diff of new files: each with its path and its line range."""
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


def make_requirement(text: str) -> Requirement:
    """Return the one requirement of a call; its quote is its own text, as in a short card."""
    return validate_stored_requirement(
        {"req_id": "REQ-001", "text": text, "quote": text, "category": "functional"}
    )


def call_check(
    llm_client: LLMClient, call_input: CallInput, prompt_version: str, ledger: JsonLinesLedger
) -> CallResult:
    """Run check_pr once for one input; an error is retried once, then recorded."""
    requirement = make_requirement(call_input.requirement_text)
    diff = format_chunks_as_diff(call_input.chunks)
    last_error = ""
    for attempt in (1, 2):
        run_entries: list[LedgerEntry] = []
        try:
            check_result = check_pr(
                [requirement],
                diff,
                llm_client,
                prompt_version=prompt_version,
                run_entries=run_entries,
                ledger=ledger,
            )
        except LLMProviderError as error:
            if DAILY_QUOTA_MARK in str(error):
                raise DailyQuotaError(str(error).splitlines()[0]) from error
            # A wrong key or model stops the test: it is a setup error, not a result.
            if not error.is_temporary and error.status_code != 429:
                raise
            last_error = f"{type(error).__name__}: {str(error).splitlines()[0]}"
        except ValueError as error:
            # A broken answer (pydantic ValidationError is a ValueError) counts like a failed call.
            last_error = f"{type(error).__name__}: {str(error).splitlines()[0]}"
        else:
            status = check_result.statuses[0]
            return CallResult(
                call_input,
                status=status.status,
                reason=status.reason,
                is_gate_changed=status.reason.startswith(GATE_REASON_PREFIX)
                or status.reason.startswith(MODEL_NOT_IN_THIS_PR_REASON_PREFIX),
            )
        logger.warning("%s %s %s: attempt %d failed", *describe_call(call_input), attempt)
    return CallResult(call_input, error=last_error)


def make_answer_key(call_input: CallInput, model_name: str, prompt_version: str) -> str:
    """Return a key for everything that decides an answer: model, prompt, requirement, code."""
    content = "\n".join(
        [
            model_name,
            prompt_version,
            call_input.requirement_text,
            format_chunks_as_diff(call_input.chunks),
        ]
    )
    return compute_sha256(content.encode("utf-8"))


def read_saved_answers(path: Path) -> dict[str, dict[str, Any]]:
    """Return the saved answers by key; no file means no answers yet."""
    return {answer["key"]: answer for answer in read_json_lines(path)}


def save_answer(path: Path, key: str, result: CallResult) -> None:
    """Append one answered call to the answers file."""
    call_input = result.call_input
    answer = {
        "key": key,
        "item_id": call_input.item_id,
        "language": call_input.language,
        "run_name": call_input.run_name,
        "status": result.status,
        "reason": result.reason,
        "is_gate_changed": result.is_gate_changed,
        "saved_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    append_json_line(path, answer)


def make_saved_result(call_input: CallInput, answer: dict[str, Any]) -> CallResult:
    """Return the result of a call from its saved answer."""
    return CallResult(
        call_input,
        status=answer["status"],
        reason=answer["reason"],
        is_gate_changed=answer["is_gate_changed"],
    )


def describe_call(call_input: CallInput) -> tuple[str, str, str]:
    """Return the item id, language and run name of a call, for log lines."""
    return call_input.item_id, call_input.language, call_input.run_name


def find_dropped_items(results: list[CallResult]) -> set[tuple[str, str]]:
    """Return the (item id, language) pairs with a failed call: they leave all their runs."""
    return {
        (result.call_input.item_id, result.call_input.language)
        for result in results
        if result.error is not None
    }


def compute_share(results: list[CallResult], statuses: tuple[str, ...]) -> float | None:
    """Return the share of results with one of the statuses; None when there are no results."""
    if not results:
        return None
    return sum(1 for result in results if result.status in statuses) / len(results)


def compute_recall_threshold(a_hit: float, a_miss: float, allowed_false_alarms: float) -> float:
    """Return r_min = 1 - B / (a_miss - a_hit), rounded up to the next 0.05, never below 0.6."""
    extra_false_alarms_per_miss = a_miss - a_hit
    if extra_false_alarms_per_miss <= allowed_false_alarms:
        return RECALL_FLOOR
    threshold = 1 - allowed_false_alarms / extra_false_alarms_per_miss
    # The small epsilon keeps 0.95 at 0.95 when float arithmetic gives 0.9500000001.
    steps = math.ceil(threshold / THRESHOLD_STEP - 1e-9)
    return max(RECALL_FLOOR, round(steps * THRESHOLD_STEP, 2))


def compute_language_numbers(
    results: list[CallResult], language: str, allowed_false_alarms: float
) -> LanguageNumbers:
    """Return a_hit, a_miss, d_neg and r_min of one language, without dropped items."""
    dropped_items = find_dropped_items(results)
    kept_results = [
        result
        for result in results
        if result.call_input.language == language
        and (result.call_input.item_id, language) not in dropped_items
    ]
    by_run: dict[RunName, list[CallResult]] = {
        "hit": [],
        "miss": [],
        "negative": [],
        "multi_hit": [],
        "partial": [],
    }
    for result in kept_results:
        by_run[result.call_input.run_name].append(result)
    a_hit = compute_share(by_run["hit"], FALSE_ALARM_STATUSES)
    a_miss = compute_share(by_run["miss"], FALSE_ALARM_STATUSES)
    d_neg = compute_share(by_run["negative"], ("MISSING",))
    r_min = None
    if a_hit is not None and a_miss is not None:
        r_min = compute_recall_threshold(a_hit, a_miss, allowed_false_alarms)
    negative_statuses: dict[str, int] = {}
    for result in by_run["negative"]:
        status = result.status or "error"
        negative_statuses[status] = negative_statuses.get(status, 0) + 1
    return LanguageNumbers(
        language=language,
        a_hit=a_hit,
        a_miss=a_miss,
        d_neg=d_neg,
        r_min=r_min,
        hit_count=len(by_run["hit"]),
        miss_count=len(by_run["miss"]),
        negative_count=len(by_run["negative"]),
        negative_statuses=negative_statuses,
        a_multi_hit=compute_share(by_run["multi_hit"], FALSE_ALARM_STATUSES),
        a_partial=compute_share(by_run["partial"], FALSE_ALARM_STATUSES),
        multi_hit_count=len(by_run["multi_hit"]),
        partial_count=len(by_run["partial"]),
    )


def format_share(value: float | None) -> str:
    """Return a share with two digits, or n/a."""
    if value is None:
        return "n/a"
    return f"{value:.2f}"


def describe_chunks(call_input: CallInput) -> str:
    """Return the chunks of a call as short path:lines labels, with the top-up count."""
    labels = [
        f"{Path(chunk.path).name}:{chunk.start_line}-{chunk.end_line}"
        for chunk in call_input.chunks
    ]
    text = ", ".join(labels)
    if call_input.topped_up_count:
        text += f" (topped up: {call_input.topped_up_count})"
    return text


def make_table_cell(text: str) -> str:
    """Return text that is safe inside one Markdown table cell."""
    return " ".join(text.split()).replace("|", "\\|")


def format_report(
    results: list[CallResult],
    numbers: list[LanguageNumbers],
    settings: dict[str, str],
    allowed_false_alarms: float,
    required_gap_share: float,
) -> str:
    """Return the Markdown report: settings, numbers per language, verdicts and every call."""
    lines = ["# Miss-cost test (retrieval gate step 0, PRD F-10)", ""]
    lines.extend(f"- {name}: {value}" for name, value in settings.items())
    lines.append(f"- B (extra false alarms per requirement): {allowed_false_alarms}")
    lines.append(f"- D (minimum share of real gaps caught): {required_gap_share}")
    lines.extend(
        [
            "",
            "Small sample: with 10 negatives one requirement moves d_neg by 0.10, and with 20",
            "positives one moves a_hit or a_miss by 0.05. Read the numbers as a signal.",
            "",
            "| Language | a_hit | a_miss | d_neg | r_min | d_neg >= D? | calls hit / miss / neg |",
            "|---|---|---|---|---|---|---|",
        ]
    )
    for language_numbers in numbers:
        if language_numbers.d_neg is None:
            verdict = "n/a"
        elif language_numbers.d_neg >= required_gap_share:
            verdict = "yes"
        else:
            verdict = "**no**"
        r_min_text = "n/a" if language_numbers.r_min is None else f"{language_numbers.r_min:.2f}"
        lines.append(
            f"| {language_numbers.language} | {format_share(language_numbers.a_hit)} | "
            f"{format_share(language_numbers.a_miss)} | {format_share(language_numbers.d_neg)} | "
            f"{r_min_text} | {verdict} | {language_numbers.hit_count} / "
            f"{language_numbers.miss_count} / {language_numbers.negative_count} |"
        )
    lines.extend(
        [
            "",
            "Requirements that live in several chunks (not in r_min): false alarms with every",
            "chunk shown, and with only some of them shown.",
            "",
            "| Language | a_multi_hit | a_partial | calls full / partial |",
            "|---|---|---|---|",
        ]
    )
    for language_numbers in numbers:
        lines.append(
            f"| {language_numbers.language} | {format_share(language_numbers.a_multi_hit)} | "
            f"{format_share(language_numbers.a_partial)} | {language_numbers.multi_hit_count} / "
            f"{language_numbers.partial_count} |"
        )
    lines.append("")
    for language_numbers in numbers:
        statuses = ", ".join(
            f"{status} {count}"
            for status, count in sorted(language_numbers.negative_statuses.items())
        )
        lines.append(f"- {language_numbers.language} negatives: {statuses or 'none'}")
        if language_numbers.a_miss is not None and language_numbers.d_neg is not None:
            gap = abs(language_numbers.a_miss - language_numbers.d_neg)
            if gap > CONSISTENCY_LIMIT:
                lines.append(
                    f"  - **consistency:** a_miss and d_neg differ by {gap:.2f} (over "
                    f"{CONSISTENCY_LIMIT}): look again at the data (a half-done negative, a "
                    "positive with several implementing chunks) before using the numbers."
                )
    lines.extend(["", "## Calls to look at", ""])
    worth_a_look = []
    for result in results:
        call_input = result.call_input
        if call_input.run_name == "partial" and result.status == "DONE":
            worth_a_look.append(f"DONE on half of the code (read its quote): {format_call(result)}")
        if call_input.run_name in ("hit", "multi_hit") and result.status not in (None, "DONE"):
            worth_a_look.append(f"model error, not a retrieval effect: {format_call(result)}")
        if call_input.run_name == "negative" and result.status == "DONE":
            worth_a_look.append(f"**DONE on a negative (worst error):** {format_call(result)}")
        if call_input.run_name == "negative" and result.status == "CONTRADICTED":
            worth_a_look.append(f"CONTRADICTED on a negative: {format_call(result)}")
        if result.error is not None:
            worth_a_look.append(f"dropped after a retry: {format_call(result)} ({result.error})")
    lines.extend(f"- {line}" for line in worth_a_look or ["none"])
    lines.extend(
        [
            "",
            "## Every call",
            "",
            "| Item | Lang | Run | Status | Gate | Chunks shown | Reason |",
            "|---|---|---|---|---|---|---|",
        ]
    )
    for result in results:
        call_input = result.call_input
        lines.append(
            f"| {call_input.item_id} | {call_input.language} | {call_input.run_name} | "
            f"{result.status or 'error'} | {'yes' if result.is_gate_changed else ''} | "
            f"{make_table_cell(describe_chunks(call_input))} | "
            f"{make_table_cell(result.reason or result.error or '')} |"
        )
    return "\n".join(lines) + "\n"


def format_call(result: CallResult) -> str:
    """Return one call as "C04 he miss: MISSING (reason)"."""
    call_input = result.call_input
    return (
        f"{call_input.item_id} {call_input.language} {call_input.run_name}: "
        f"{result.status or 'error'} ({make_table_cell(result.reason)})"
    )


def describe_pairs_path(pairs_path: Path) -> str:
    """Return the pairs file path from the repo root when it lies inside the repo, else as given."""
    if pairs_path.resolve().is_relative_to(REPO_ROOT):
        return pairs_path.resolve().relative_to(REPO_ROOT).as_posix()
    return pairs_path.as_posix()


def describe_codebases(chunks_by_codebase: dict[str, dict[str, list[CodeChunk]]]) -> str:
    """Return the codebases the calls showed code of: one name, or how many there were."""
    names = sorted(chunks_by_codebase)
    if len(names) == 1:
        return names[0]
    return f"{len(names)} codebases (each pair shown code of its own)"


def print_dry_run(call_inputs: list[CallInput]) -> None:
    """Print what every call would show, with no model call."""
    for call_input in call_inputs:
        print(
            f"{call_input.item_id} {call_input.language} {call_input.run_name}: "
            f"{describe_chunks(call_input)}"
        )
    run_counts: dict[str, int] = {}
    for call_input in call_inputs:
        run_counts[call_input.run_name] = run_counts.get(call_input.run_name, 0) + 1
    print(f"{len(call_inputs)} calls: {run_counts}")


def check_share(value: str) -> float:
    """Return a share between 0 and 1 from the command line; argparse shows the error."""
    share = float(value)
    if not 0 < share < 1:
        raise argparse.ArgumentTypeError(f"{value} is not between 0 and 1")
    return share


def check_chunk_count(value: str) -> int:
    """Return a whole number of chunks of at least 1 from the command line."""
    count = int(value)
    if count < 1:
        raise argparse.ArgumentTypeError(f"{value} is not a chunk count of at least 1")
    return count


def find_item_with_too_many_parts(items: list[GateItem], chunks_shown: int) -> GateItem | None:
    """Return the requirement with the most parts when a call cannot show all of them, else None.

    The multi-chunk hit run shows every part, so chunks_shown must be at least the largest part
    count; checked before any code is cut, so a wrong flag fails at once, not minutes later.
    """
    if not items:
        return None
    largest = max(items, key=lambda item: len(item.parts))
    if len(largest.parts) > chunks_shown:
        return largest
    return None


def make_run_settings(
    arguments: argparse.Namespace,
    provider_and_model: str,
    chunks_by_codebase: dict[str, dict[str, list[CodeChunk]]],
    now: datetime,
) -> dict[str, str]:
    """Return the settings lines at the top of the report: what this run showed and asked."""
    return {
        "date": now.strftime("%Y-%m-%d %H:%M UTC"),
        "provider / model": provider_and_model,
        "check_pr prompt": arguments.prompt_version,
        "temperature": "0 (set by the adapter)",
        "seed of the chunk choice": str(arguments.seed),
        "chunks shown per call": str(arguments.chunks_shown),
        "code": describe_codebases(chunks_by_codebase),
        "pairs file": describe_pairs_path(arguments.pairs),
    }


def parse_arguments() -> argparse.Namespace:
    """Read the command line; B and D are required unless it is a dry run."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pairs", type=Path, default=PAIRS_PATH)
    parser.add_argument("--provider", default=config.LLM_PROVIDER, choices=list(DEFAULT_MODELS))
    parser.add_argument("--prompt-version", default=PROMPT_VERSION)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument(
        "--source-commit", default=SOURCE_COMMIT, help="the commit whose code the chunks come from"
    )
    parser.add_argument(
        "--allowed-false-alarms", type=check_share, help="B, written by the owner before the run"
    )
    parser.add_argument(
        "--required-gap-share", type=check_share, help="D, written by the owner before the run"
    )
    parser.add_argument(
        "--chunks-shown",
        type=check_chunk_count,
        default=CHUNKS_SHOWN,
        help="chunks one call shows: the k of the retrieval being priced",
    )
    parser.add_argument(
        "--ranking",
        type=Path,
        help="a file of search_ranking.py: show the top chunks of a real search",
    )
    parser.add_argument("--dry-run", action="store_true", help="show the inputs, call no model")
    arguments = parser.parse_args()
    if not arguments.dry_run and (
        arguments.allowed_false_alarms is None or arguments.required_gap_share is None
    ):
        parser.error("--allowed-false-alarms (B) and --required-gap-share (D) are required")
    if not has_commit(arguments.source_commit):
        parser.error(f"no commit {arguments.source_commit} in this clone")
    if not get_prompt_path("check_pr", arguments.prompt_version).is_file():
        parser.error(f"no check_pr prompt {arguments.prompt_version}")
    return arguments


def main() -> None:
    """Command-line entry: build the inputs, run every call, write the report."""
    arguments = parse_arguments()
    config.configure_logging()
    # The report holds Hebrew; the Windows console code page has none.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    items = read_gate_items(arguments.pairs)
    too_large = find_item_with_too_many_parts(items, arguments.chunks_shown)
    if too_large is not None:
        raise SystemExit(
            f"--chunks-shown {arguments.chunks_shown} is below the {len(too_large.parts)} parts "
            f"of requirement {too_large.item_id}; use at least {len(too_large.parts)}"
        )
    ranking = None
    if arguments.ranking is not None:
        try:
            ranking = read_search_ranking(arguments.ranking, arguments.pairs)
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise SystemExit(f"--ranking {arguments.ranking}: {error}") from error
        if arguments.chunks_shown > ranking.depth:
            raise SystemExit(
                f"--chunks-shown {arguments.chunks_shown} is more than the {ranking.depth} chunks "
                "the ranking keeps per requirement"
            )
    chunks_by_codebase, codebase_by_item = chunk_item_codebases(
        items, arguments.pairs, arguments.source_commit
    )
    ranking_settings: dict[str, str] = {}
    if ranking is None:
        call_inputs = build_call_inputs(
            items, chunks_by_codebase, codebase_by_item, arguments.seed, arguments.chunks_shown
        )
    else:
        try:
            call_inputs, search_misses = build_ranked_call_inputs(
                items,
                chunks_by_codebase,
                codebase_by_item,
                ranking,
                arguments.seed,
                arguments.chunks_shown,
            )
        except ValueError as error:
            raise SystemExit(f"--ranking {arguments.ranking}: {error}") from error
        ranking_settings = {
            "chunks chosen by": f"dense search with {ranking.model_name} ({arguments.ranking.name})",
            "search misses, not asked": ", ".join(search_misses) or "none",
        }
    if arguments.dry_run:
        print_dry_run(call_inputs)
        for name, value in ranking_settings.items():
            print(f"{name}: {value}")
        return

    llm_client = make_llm_client(arguments.provider)
    ledger = JsonLinesLedger(config.DATA_DIR / LEDGER_FILE_NAME)
    model_name = f"{llm_client.provider}/{llm_client.model}"
    saved_answers = read_saved_answers(ANSWERS_PATH)
    results = []
    for number, call_input in enumerate(call_inputs, start=1):
        key = make_answer_key(call_input, model_name, arguments.prompt_version)
        if key in saved_answers:
            results.append(make_saved_result(call_input, saved_answers[key]))
            continue
        logger.info("call %d of %d: %s %s %s", number, len(call_inputs), *describe_call(call_input))
        try:
            result = call_check(llm_client, call_input, arguments.prompt_version, ledger)
        except DailyQuotaError as error:
            # A report with a part of the calls would be read as a result, so none is written.
            all_keys = {
                make_answer_key(each, model_name, arguments.prompt_version) for each in call_inputs
            }
            answered_count = len(all_keys & read_saved_answers(ANSWERS_PATH).keys())
            sys.exit(
                f"Daily quota used up: {error}\n{answered_count} of {len(call_inputs)} calls have "
                f"a saved answer. Run the same command after 00:00 UTC."
            )
        if result.error is None:
            save_answer(ANSWERS_PATH, key, result)
        results.append(result)

    numbers = [
        compute_language_numbers(results, language, arguments.allowed_false_alarms)
        for language in LANGUAGES
    ]
    now = datetime.now(UTC)
    settings = make_run_settings(
        arguments, f"{llm_client.provider} / {llm_client.model}", chunks_by_codebase, now
    )
    settings.update(ranking_settings)
    report = format_report(
        results,
        numbers,
        settings,
        arguments.allowed_false_alarms,
        arguments.required_gap_share,
    )
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    report_path = RESULTS_DIR / f"miss_cost_{now:%Y%m%dT%H%M%SZ}.md"
    report_path.write_text(report, encoding="utf-8")
    print(report)
    print(f"Report: {report_path.relative_to(REPO_ROOT).as_posix()}")


if __name__ == "__main__":
    main()
