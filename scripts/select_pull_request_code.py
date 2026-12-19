"""Show which code the search selects for each requirement of a PR, before any prompt uses it.

A manual check of the code selection (ADR-0025) on a real branch of a local git repository, such
as the PRDrift sandbox: the changed files at the head commit are cut into chunks, each requirement
gets its English search query (one LLM call per new text, then the cache), and the k nearest chunks
are printed with their places and scores, never their code. The webhook makes the same selection for
a PR over the size cap and checks each requirement on it (application/retrieved_code.py).

Run from the repo root; it sends the code to the code search model of PRDRIFT_CODE_SEARCH_MODE
(Cloudflare in the free mode) and the requirement texts to PRDRIFT_LLM_PROVIDER:
    uv run --env-file .env python scripts/select_pull_request_code.py \\
        --repo ../prdrift-sandbox --base main --head case2-missing-cap \\
        --requirements requirements.txt

The requirements file holds one requirement per line; blank lines are skipped. The search
queries are cached in PRDRIFT_STORAGE, and every LLM call is in the ledger.
"""

import argparse
import io
import logging
import sys
from collections.abc import Sequence
from functools import partial
from pathlib import Path

from prdrift import config
from prdrift.adapters.llm.factory import make_llm_client
from prdrift.adapters.retrieval.factory import make_search_embedders
from prdrift.adapters.retrieval.tree_sitter_chunker import chunk_source_file
from prdrift.adapters.storage.factory import make_ledger, make_search_query_cache
from prdrift.adapters.vcs.local_git import (
    GitCommandError,
    InvalidRefError,
    get_code_change,
    read_file_at_commit,
)
from prdrift.application.accounting import LOCAL_TENANT_ID, LedgerEntry, new_run_id
from prdrift.application.code_selection import (
    SelectedChunkRecord,
    make_selection_record,
    select_code_for_requirements,
)
from prdrift.application.pull_request_chunks import chunk_pull_request
from prdrift.application.search_queries import CodeSearchError, SearchQueryMaker
from prdrift.domain.diff import parse_unified_diff
from prdrift.domain.models import Requirement
from prdrift.domain.requirements import make_quote_key

logger = logging.getLogger(__name__)


def read_requirements(path: Path) -> list[Requirement]:
    """Return one requirement per non-blank line of the file, numbered REQ-001, REQ-002 and so on.

    utf-8-sig: Windows PowerShell 5.1 saves UTF-8 with a BOM, which would start the first text.
    """
    lines = [line.strip() for line in path.read_text(encoding="utf-8-sig").splitlines()]
    texts = [line for line in lines if line]
    return [
        Requirement(
            req_id=f"REQ-{number:03d}",
            text=text,
            quote=text,
            quote_key=make_quote_key(text),
            category="functional",
        )
        for number, text in enumerate(texts, start=1)
    ]


def print_selection(
    requirements: Sequence[Requirement],
    selection_record: dict[str, list[SelectedChunkRecord]],
    run_entries: Sequence[LedgerEntry],
) -> None:
    """Print each requirement and its selected chunks: place, changed mark and score."""
    for requirement in requirements:
        print(f"\n{requirement.req_id}: {requirement.text}")
        chunk_records = selection_record[requirement.req_id]
        if not chunk_records:
            print("  no code to choose from")
        for rank, chunk_record in enumerate(chunk_records, start=1):
            changed_mark = "changed" if chunk_record.has_changed_lines else "context"
            print(
                f"  {rank:2d}. {chunk_record.similarity:.3f}  {changed_mark:7s}  "
                f"{chunk_record.path}:{chunk_record.start_line}-{chunk_record.end_line}"
            )
    failed_count = sum(not entry.ok for entry in run_entries)
    print(f"\nLLM calls for search queries: {len(run_entries)} ({failed_count} failed)")


def main() -> int:
    """Select the code of each requirement for one branch and print it; 1 on any failure."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, required=True, help="a local git repository")
    parser.add_argument("--base", required=True, help="the branch the PR goes into, e.g. main")
    parser.add_argument("--head", required=True, help="the PR's branch")
    parser.add_argument("--requirements", type=Path, required=True, help="one requirement a line")
    arguments = parser.parse_args()
    config.configure_logging()
    # A requirement may be in Hebrew or any language, which the Windows console code page cannot
    # print. A stream replaced by an IDE or a test may have no reconfigure(); it stays as it is.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")

    try:
        requirements = read_requirements(arguments.requirements)
        code_change = get_code_change(arguments.repo, arguments.base, arguments.head)
        search_embedders = make_search_embedders()
    # A wrong path, branch name or setting is the user's input: one line, no traceback.
    # UnicodeDecodeError is a ValueError, InvalidRefError too.
    except (OSError, GitCommandError, InvalidRefError, ValueError) as error:
        print(f"Cannot start: {error}", file=sys.stderr)
        return 1
    if not requirements:
        parser.error(f"{arguments.requirements} holds no requirement")
    try:
        chunk_file = partial(
            chunk_source_file,
            max_search_text_bytes=search_embedders.passage_embedder.max_text_bytes,
        )
        chunked = chunk_pull_request(
            parse_unified_diff(code_change.diff),
            partial(read_file_at_commit, arguments.repo, code_change.head_sha),
            chunk_file,
        )
        run_entries: list[LedgerEntry] = []
        search_query_maker = SearchQueryMaker(
            tenant_id=LOCAL_TENANT_ID,
            cache=make_search_query_cache(config.STORAGE, config.DATA_DIR),
            llm_client=make_llm_client(config.LLM_PROVIDER),
            run_id=new_run_id(),
            ledger=make_ledger(config.STORAGE, config.DATA_DIR),
            run_entries=run_entries,
        )
        selection = select_code_for_requirements(
            requirements,
            chunked.pull_request_chunks,
            search_embedders,
            search_query_maker,
            config.read_chunks_per_requirement(),
        )
    except CodeSearchError as error:
        print(f"Code search failed: {error}", file=sys.stderr)
        return 1
    # A setup error found on the way: an unknown LLM provider, a paid model without a price,
    # a bad PRDRIFT_CHUNKS_PER_REQUIREMENT.
    except ValueError as error:
        print(f"Setup error: {error}", file=sys.stderr)
        return 1
    finally:
        search_embedders.close()

    print(
        f"{code_change.head_ref} at {code_change.head_sha[:12]}: "
        f"{len(chunked.pull_request_chunks)} chunks searched with {selection.model_name}"
    )
    if chunked.masked_secret_counts:
        print(f"Secret values masked before the search: {chunked.masked_secret_counts}")
    print_selection(requirements, make_selection_record(selection), run_entries)
    return 0


if __name__ == "__main__":
    sys.exit(main())
