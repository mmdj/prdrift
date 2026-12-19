"""Time how long it takes to embed the code chunks of a small, a medium and a large PR.

Run from the repo root (needs the optional group; Cloudflare also needs its two variables in .env):
    uv run --env-file .env --extra embeddings python experiments/pull_request_chunk_timing.py
    uv run --extra embeddings python experiments/pull_request_chunk_timing.py --embedders local

Code vectors are not stored (PRD OQ-11), so every run embeds the PR's code again. This script
measures that price on real commit ranges of a git repository (by default this one), with the
same chunks for both embedders:
- local: bge-m3 through sentence-transformers on this CPU (model load timed apart);
- cloudflare: bge-m3 on Cloudflare Workers AI (ADR-0023), network time included.

Per PR it reports files, chunks, distinct texts, characters and bge-m3 tokens, then per embedder
the seconds and chunks per second. When both run, it also compares them on the same chunks: the
cosine between the two vectors of each chunk, and how many of the 5 chunks nearest to the commit
message are the same for both.

The noise filter of ADR-0015 is not built yet, so lock files are skipped here by name (--skip).
The report goes to experiments/results/pull_request_chunk_timing_{UTC time}.md (git-ignored) and
to stdout.
"""

import argparse
import logging
import os
import platform
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from fnmatch import fnmatch
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from statistics import mean
from typing import NamedTuple

from pydantic import SecretStr

from prdrift import config
from prdrift.adapters.retrieval.cloudflare_embedder import CloudflareEmbedder
from prdrift.adapters.retrieval.sentence_transformers_embedder import (
    SentenceTransformersEmbedder,
)
from prdrift.adapters.retrieval.tree_sitter_chunker import chunk_source_file
from prdrift.adapters.vcs.local_git import GitCommandError, get_code_change, run_git
from prdrift.application.embedder import Embedder, cosine_similarity
from prdrift.application.pull_request_chunks import (
    PullRequestCodeIndex,
    chunk_pull_request,
    embed_pull_request_chunks,
)
from prdrift.domain.code_chunks import PullRequestChunk
from prdrift.domain.diff import ChangedFile, parse_unified_diff

logger = logging.getLogger(__name__)

RESULTS_DIR = Path("experiments/results")
# Commit ranges of this repository, as "label=base..head". Small: one fix (7 files). Medium: one
# feature (17 files). Large: the three cards of the embedder, pgvector and model revision work.
DEFAULT_PULL_REQUESTS = (
    "small=95d8658~1..95d8658",
    "medium=29b2f4c~1..29b2f4c",
    "large=85d98d0~1..95d8658",
)
DEFAULT_SKIPPED_PATTERNS = ("*.lock", "package-lock.json", "*.min.js")
EMBEDDER_NAMES = ("local", "cloudflare")
NEAREST_CHUNK_COUNT = 5
# ADR-0023: Workers AI charges bge-m3 by input tokens.
CLOUDFLARE_USD_PER_MILLION_TOKENS = 0.012
CLOUDFLARE_API_TOKEN_VARIABLE = "PRDRIFT_CLOUDFLARE_API_TOKEN"
CLOUDFLARE_ACCOUNT_ID_VARIABLE = "PRDRIFT_CLOUDFLARE_ACCOUNT_ID"


class PullRequestRange(NamedTuple):
    label: str
    base_ref: str
    head_ref: str


class PullRequestCode(NamedTuple):
    pull_request: PullRequestRange
    changed_file_count: int
    chunked_file_count: int
    chunks: list[PullRequestChunk]
    commit_message: str


class EmbeddingTiming(NamedTuple):
    embedder_name: str
    seconds: float
    index: PullRequestCodeIndex


def read_pull_request_range(text: str) -> PullRequestRange:
    """Return the range of "label=base..head"; anything else is a CLI error."""
    label, separator, commit_range = text.partition("=")
    base_ref, range_separator, head_ref = commit_range.partition("..")
    if not (separator and range_separator and label and base_ref and head_ref):
        raise argparse.ArgumentTypeError(f"expected label=base..head, got {text!r}")
    return PullRequestRange(label, base_ref, head_ref)


def read_file_at_commit(repo_path: Path, commit_sha: str, path: str) -> str | None:
    """Return the file's text at the commit, or None when it is not there."""
    try:
        return run_git(repo_path, "show", f"{commit_sha}:{path}")
    except GitCommandError:
        return None


def collect_pull_request_code(
    repo_path: Path, pull_request: PullRequestRange, skipped_patterns: Sequence[str]
) -> PullRequestCode:
    """Return the chunks of the range's changed files, without the files that match a pattern."""
    # rev-parse first: get_code_change() refuses refs that git could read as an option.
    base_sha = run_git(repo_path, "rev-parse", pull_request.base_ref).strip()
    head_sha = run_git(repo_path, "rev-parse", pull_request.head_ref).strip()
    code_change = get_code_change(repo_path, base_sha, head_sha)
    changed_files = parse_unified_diff(code_change.diff)
    kept_files: list[ChangedFile] = [
        changed_file
        for changed_file in changed_files
        if not any(fnmatch(Path(changed_file.path).name, pattern) for pattern in skipped_patterns)
    ]
    chunks = chunk_pull_request(
        kept_files,
        lambda path: read_file_at_commit(repo_path, head_sha, path),
        chunk_source_file,
    )
    chunked_paths = {chunk.chunk.path for chunk in chunks}
    commit_message = run_git(repo_path, "log", "-1", "--format=%s", head_sha).strip()
    return PullRequestCode(
        pull_request, len(changed_files), len(chunked_paths), chunks, commit_message
    )


def time_embedding(
    embedder_name: str, embedder: Embedder, chunks: Sequence[PullRequestChunk]
) -> EmbeddingTiming:
    """Return the seconds embed_pull_request_chunks() takes for these chunks."""
    started = time.perf_counter()
    index = embed_pull_request_chunks(chunks, embedder)
    return EmbeddingTiming(embedder_name, time.perf_counter() - started, index)


def count_tokens(local_embedder: SentenceTransformersEmbedder, texts: Sequence[str]) -> int | None:
    """Return the bge-m3 tokens of the texts, or None when the tokenizer is not reachable."""
    tokenizer = getattr(local_embedder.get_model().encoder, "tokenizer", None)
    if tokenizer is None:
        return None
    return sum(len(tokenizer(text, add_special_tokens=True)["input_ids"]) for text in texts)


def compare_embedders(
    first: EmbeddingTiming,
    second: EmbeddingTiming,
    first_query: list[float],
    second_query: list[float],
) -> tuple[float, float, int]:
    """Return the mean and the lowest cosine between the two vectors of each chunk, and the overlap.

    Both indexes hold the same chunks in the same order, so their vectors can be paired.
    """
    similarities = [
        cosine_similarity(first_vector, second_vector)
        for first_vector, second_vector in zip(
            first.index.vectors, second.index.vectors, strict=True
        )
    ]
    first_nearest = {
        (found.pull_request_chunk.chunk.path, found.pull_request_chunk.chunk.start_line)
        for found in first.index.find_nearest(
            first_query, NEAREST_CHUNK_COUNT, first.index.model_name
        )
    }
    second_nearest = {
        (found.pull_request_chunk.chunk.path, found.pull_request_chunk.chunk.start_line)
        for found in second.index.find_nearest(
            second_query, NEAREST_CHUNK_COUNT, second.index.model_name
        )
    }
    return mean(similarities), min(similarities), len(first_nearest & second_nearest)


def make_cloudflare_embedder() -> CloudflareEmbedder:
    """Return the Cloudflare embedder from the two PRDrift variables; fail fast when one is missing."""
    api_token = os.environ.get(CLOUDFLARE_API_TOKEN_VARIABLE)
    account_id = os.environ.get(CLOUDFLARE_ACCOUNT_ID_VARIABLE)
    if not api_token or not account_id:
        raise SystemExit(
            f"{CLOUDFLARE_API_TOKEN_VARIABLE} and {CLOUDFLARE_ACCOUNT_ID_VARIABLE} must be set: "
            "run with 'uv run --env-file .env ...', or pass --embedders local"
        )
    return CloudflareEmbedder(api_token=SecretStr(api_token), account_id=account_id)


def get_package_version(package: str) -> str:
    """Return the installed version of a package, or "not installed"."""
    try:
        return version(package)
    except PackageNotFoundError:
        return "not installed"


def describe_hardware() -> str:
    """Return one line about the CPU, the OS and the library versions the numbers depend on."""
    return (
        f"{platform.processor() or platform.machine()}, {os.cpu_count()} logical CPUs, "
        f"{platform.system()} {platform.release()}, Python {platform.python_version()}, "
        f"torch {get_package_version('torch')}, "
        f"sentence-transformers {get_package_version('sentence-transformers')}"
    )


def format_seconds_per_chunk(timing: EmbeddingTiming, chunk_count: int) -> str:
    """Return "{seconds} s ({chunks per second} chunks/s)" for a table cell."""
    if timing.seconds > 0 and chunk_count:
        return f"{timing.seconds:.1f} s ({chunk_count / timing.seconds:.1f} chunks/s)"
    return f"{timing.seconds:.1f} s"


def main() -> None:
    """Chunk the PRs, embed the same chunks with each embedder and write the report."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, default=Path())
    parser.add_argument(
        "--pull-request",
        dest="pull_requests",
        type=read_pull_request_range,
        nargs="+",
        default=[read_pull_request_range(text) for text in DEFAULT_PULL_REQUESTS],
        metavar="LABEL=BASE..HEAD",
    )
    parser.add_argument("--embedders", nargs="+", choices=EMBEDDER_NAMES, default=EMBEDDER_NAMES)
    parser.add_argument("--skip", nargs="*", default=list(DEFAULT_SKIPPED_PATTERNS))
    arguments = parser.parse_args()
    config.configure_logging()

    local_embedder = SentenceTransformersEmbedder(text_role="passage")
    # The question is embedded in the "query" role; the loaded model is shared, not loaded twice.
    local_query_embedder = SentenceTransformersEmbedder(
        text_role="query", load_model=lambda _model_name: local_embedder.get_model()
    )
    load_started = time.perf_counter()
    local_embedder.get_model()
    load_seconds = time.perf_counter() - load_started
    cloudflare_embedder = None
    if "cloudflare" in arguments.embedders:
        cloudflare_embedder = make_cloudflare_embedder()

    now = datetime.now(UTC)
    lines = [
        f"# Embedding time of PR code chunks — {now.date().isoformat()}",
        "",
        f"Hardware: {describe_hardware()}.",
        (
            f"Local model: {local_embedder.model_name} at {local_embedder.model_revision}, "
            f"loaded in {load_seconds:.1f} s (not counted below)."
        ),
        (
            f"Repository: {arguments.repo.resolve().name}; "
            f"skipped by name: {', '.join(arguments.skip)}."
        ),
        "",
        "| PR | range | files changed / chunked | chunks (changed) | distinct texts "
        "| characters | tokens | " + " | ".join(arguments.embedders) + " |",
        "|---|---|---|---|---|---|---|" + "---|" * len(arguments.embedders),
    ]
    comparison_lines = []
    try:
        for pull_request in arguments.pull_requests:
            code = collect_pull_request_code(arguments.repo, pull_request, arguments.skip)
            chunk_count = len(code.chunks)
            changed_count = sum(chunk.has_changed_lines for chunk in code.chunks)
            distinct_texts = list(dict.fromkeys(chunk.chunk.text for chunk in code.chunks))
            character_count = sum(len(text) for text in distinct_texts)
            token_count = count_tokens(local_embedder, distinct_texts)
            timings: dict[str, EmbeddingTiming] = {}
            if "local" in arguments.embedders:
                timings["local"] = time_embedding("local", local_embedder, code.chunks)
            if cloudflare_embedder is not None:
                timings["cloudflare"] = time_embedding(
                    "cloudflare", cloudflare_embedder, code.chunks
                )
            cells = [format_seconds_per_chunk(timings[name], chunk_count) for name in timings]
            if token_count is None:
                token_text = "n/a"
            else:
                cost = token_count / 1_000_000 * CLOUDFLARE_USD_PER_MILLION_TOKENS
                token_text = f"{token_count} (${cost:.5f} on Cloudflare)"
            lines.append(
                f"| {pull_request.label} | `{pull_request.base_ref}..{pull_request.head_ref}` "
                f"| {code.changed_file_count} / {code.chunked_file_count} "
                f"| {chunk_count} ({changed_count}) | {len(distinct_texts)} | {character_count} "
                f"| {token_text} | " + " | ".join(cells) + " |"
            )
            if cloudflare_embedder is not None and len(timings) == 2 and chunk_count:
                local_query = local_query_embedder.embed([code.commit_message])[0]
                cloudflare_query = cloudflare_embedder.embed([code.commit_message])[0]
                mean_similarity, lowest_similarity, overlap = compare_embedders(
                    timings["local"], timings["cloudflare"], local_query, cloudflare_query
                )
                comparison_lines.append(
                    f"| {pull_request.label} | {mean_similarity:.4f} | {lowest_similarity:.4f} "
                    f"| {overlap} of {min(NEAREST_CHUNK_COUNT, chunk_count)} "
                    f"| {code.commit_message} |"
                )
    finally:
        if cloudflare_embedder is not None:
            cloudflare_embedder.close()

    if comparison_lines:
        lines += [
            "",
            (
                "Same chunks, both embedders: cosine between the local and the Cloudflare vector "
                f"of each chunk, and the overlap of the {NEAREST_CHUNK_COUNT} chunks nearest to "
                "the commit message."
            ),
            "",
            "| PR | mean cosine | lowest cosine | same nearest chunks | query |",
            "|---|---|---|---|---|",
            *comparison_lines,
        ]
    report = "\n".join(lines) + "\n"
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    report_path = RESULTS_DIR / f"pull_request_chunk_timing_{now.strftime('%Y%m%dT%H%M%SZ')}.md"
    report_path.write_text(report, encoding="utf-8")
    print(report)
    print(f"Written to {report_path}")


if __name__ == "__main__":
    main()
