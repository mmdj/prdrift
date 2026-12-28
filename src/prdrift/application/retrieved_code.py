"""The check of a PR over the size cap: each requirement on the code the search found for it.

A diff over MAX_DIFF_CHARACTERS is not sent whole (ADR-0025, decision 5). The changed files the noise
filter kept are read at the PR's head commit and cut into chunks with their secret values masked
(pull_request_chunks.py); each requirement gets its k nearest chunks (code_selection.py) and is
checked in its own call of prompt check_pr v5, which shows those chunks as a diff of new files with
their paths and line ranges. The statuses are joined in the order of the requirements, every call
goes through the accounting wrapper, and the run's cost is their sum.

The answer of each requirement is cached on its own, under a key made of that requirement, its
chunks (inside the diff text) and the search model: a different selection is never served from the
cache, and a run sent again after a failed call pays only for the calls that did not finish.

A call that sees one requirement cannot judge behaviour that no requirement describes, so that list
is left out. Only the reports of text addressed to an AI reviewer (prompt rule 8) are kept: they
warn about the PR itself, not about a requirement, and the injection case 6 needs them.

A failed code search (Cloudflare down or its daily allowance used up, Voyage refusing, the rewrite
call failing) raises CodeSearchError: the run fails and says so in the PR comment. It never falls
back to another way of checking or to another embedding model (ADR-0023 point 4).
"""

import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from prdrift.application.accounting import AccountedEmbedder, Ledger, LedgerEntry
from prdrift.application.check_cache import CheckCache, make_check_cache_key
from prdrift.application.check_pr import (
    RETRIEVED_CODE_PROMPT_VERSION,
    check_pr,
    is_reviewer_text_report,
)
from prdrift.application.code_selection import (
    PullRequestCodeSearch,
    SelectedChunkRecord,
    make_selection_record,
)
from prdrift.application.embedder import SearchEmbedders
from prdrift.application.extract_requirements import PROMPT_VERSION as EXTRACTION_PROMPT_VERSION
from prdrift.application.llm_client import LLMClient
from prdrift.application.pull_request_chunks import (
    FoundChunk,
    HeadFileReader,
    chunk_pull_request,
)
from prdrift.application.search_queries import CodeSearchError, SearchQueryCache, SearchQueryMaker
from prdrift.application.storage_errors import StorageWriteError
from prdrift.domain.code_chunks import CodeChunk, format_chunks_as_diff
from prdrift.domain.diff import ChangedFile, DroppedFile
from prdrift.domain.models import CheckResult, Requirement, RequirementStatus
from prdrift.domain.secret_filter import SecretKind, is_secret_store_change
from prdrift.domain.snapshot import compute_sha256

logger = logging.getLogger(__name__)

# Takes a file's path in the repository, its text and the passage embedder's byte limit (None for
# none); returns its chunks in file order, each small enough for that limit with its header line.
SizedCodeChunker = Callable[[str, str, int | None], list[CodeChunk]]

# The status reason of a requirement when the PR has no code the search could read: no model was
# asked, because a call without code can only answer MISSING.
NO_CODE_REASON = (
    "No code of this pull request could be read to check it: every changed file is deleted, "
    "binary or unreadable."
)
# Says in the PR comment that the server lacks the code search keys, without naming them: the
# comment is public, the server log has the details.
SEARCH_NOT_SET_UP_MESSAGE = "the code search is not set up on this PRDrift server"


@dataclass(frozen=True)
class CodeSearchTools:
    """What a run needs to check a PR over the size cap; the entry point builds it once."""

    search_query_cache: SearchQueryCache
    # Makes the query and passage embedders of the code search mode. Called only for a PR over the
    # size cap, so a server without the search keys still checks every smaller PR.
    make_search_embedders: Callable[[], SearchEmbedders]
    chunk_file: SizedCodeChunker
    # k, PRDRIFT_CHUNKS_PER_REQUIREMENT: 20 by default (ADR-0025).
    chunks_per_requirement: int


@dataclass(frozen=True)
class RetrievedCodeResult:
    """One document's requirements checked on retrieved code, and what the run history keeps."""

    check_result: CheckResult
    # One key for the history row: the sha256 of the keys of every requirement's answer.
    cache_key: str
    # True when no check call was made for this document: every answer came from the cache.
    from_cache: bool
    # By req_id: the chunks each requirement was checked on, without their code (NFR-7).
    code_selection: dict[str, list[SelectedChunkRecord]]


def order_for_reading(found_chunks: Sequence[FoundChunk]) -> list[CodeChunk]:
    """Return the found chunks by file and line, so the model reads the code in file order.

    The judge showed the chunks shuffled, so their rank was never a signal the model could use;
    file order is just as free of the rank and is the same for the same chunks on every run.
    """
    chunks = [found_chunk.pull_request_chunk.chunk for found_chunk in found_chunks]
    return sorted(chunks, key=lambda chunk: (chunk.path, chunk.start_line, chunk.end_line))


def choose_reviewer_text_reports(undocumented_behaviour: Sequence[str]) -> list[str]:
    """Return only the reports of text addressed to an AI reviewer, the others left out."""
    return [behaviour for behaviour in undocumented_behaviour if is_reviewer_text_report(behaviour)]


def join_cache_keys(cache_keys: Sequence[str]) -> str:
    """Return one key for a list of answer keys: the same keys in the same order give the same key."""
    return compute_sha256(json.dumps(list(cache_keys)).encode("utf-8"))


class RetrievedCodeCheck:
    """The check of one run's PR over the size cap: chunked and embedded once, then per requirement.

    Nothing is read or embedded before the first document with accepted requirements asks for it.
    Call close() when the run ends, also after an error: it writes the embedding ledger entries
    and closes the embedders.
    """

    def __init__(
        self,
        *,
        tools: CodeSearchTools,
        changed_files: Sequence[ChangedFile],
        read_head_file: HeadFileReader,
        llm_client: LLMClient,
        tenant_id: str,
        run_id: str,
        ledger: Ledger,
        run_entries: list[LedgerEntry],
    ) -> None:
        self.tools = tools
        self.changed_files = list(changed_files)
        self.read_head_file = read_head_file
        self.llm_client = llm_client
        self.tenant_id = tenant_id
        self.run_id = run_id
        self.ledger = ledger
        self.run_entries = run_entries
        # Filled on first use; the counts stay empty when nothing was chunked.
        self.code_search: PullRequestCodeSearch | None = None
        self.search_embedders: SearchEmbedders | None = None
        self.accounted_embedders: list[AccountedEmbedder] = []
        self.masked_secret_counts: dict[SecretKind, int] = {}
        # Kept files that could not be read at the head commit: what they hold is not known, so
        # the caller turns a MISSING they may hold into NOT_VERIFIED (ADR-0015).
        self.unread_files: list[DroppedFile] = []
        # For the comment's footer: calls made in this run and answers taken from the cache.
        self.made_call_count = 0
        self.cached_answer_count = 0
        # close() runs before the comment is rendered and again when the run ends; once is enough.
        self.is_closed = False

    @property
    def search_model(self) -> str | None:
        """Return the code search model, or None when nothing has been searched yet."""
        if self.search_embedders is None:
            return None
        return self.search_embedders.query_embedder.model_name

    @property
    def secret_store_paths(self) -> list[str]:
        """Return the changed files that are secret stores: never read, chunked or sent."""
        return [
            changed_file.path
            for changed_file in self.changed_files
            if is_secret_store_change(changed_file)
        ]

    def get_code_search(self) -> PullRequestCodeSearch:
        """Return the search over the PR's chunks; the first call makes the embedders and chunks."""
        if self.code_search is not None:
            return self.code_search
        try:
            search_embedders = self.tools.make_search_embedders()
            # Kept at once: close() closes them also when a wrapper below refuses its model.
            self.search_embedders = search_embedders
            # One wrapper per role: each counts what it sends, for the run's embedding cost.
            query_embedder = AccountedEmbedder(search_embedders.query_embedder, self.run_id)
            passage_embedder = AccountedEmbedder(search_embedders.passage_embedder, self.run_id)
        # A missing key, an unknown mode or a paid model without a price: the server's setup,
        # which a new run cannot fix.
        except ValueError:
            logger.exception("run %s: the code search embedders could not be made", self.run_id)
            raise CodeSearchError(
                SEARCH_NOT_SET_UP_MESSAGE, public_reason=SEARCH_NOT_SET_UP_MESSAGE
            ) from None
        self.accounted_embedders = [query_embedder, passage_embedder]

        max_text_bytes = passage_embedder.max_text_bytes

        def chunk_file(path: str, text: str) -> list[CodeChunk]:
            """Cut one file into chunks that fit the passage embedder's byte limit."""
            return self.tools.chunk_file(path, text, max_text_bytes)

        chunked = chunk_pull_request(self.changed_files, self.read_head_file, chunk_file)
        self.masked_secret_counts = chunked.masked_secret_counts
        self.unread_files = chunked.unread_files
        search_query_maker = SearchQueryMaker(
            tenant_id=self.tenant_id,
            cache=self.tools.search_query_cache,
            llm_client=self.llm_client,
            run_id=self.run_id,
            ledger=self.ledger,
            run_entries=self.run_entries,
        )
        self.code_search = PullRequestCodeSearch(
            chunked.pull_request_chunks,
            SearchEmbedders(query_embedder=query_embedder, passage_embedder=passage_embedder),
            search_query_maker,
            self.tools.chunks_per_requirement,
        )
        return self.code_search

    def check_requirements(
        self, requirements: Sequence[Requirement], content_hash: str, check_cache: CheckCache
    ) -> RetrievedCodeResult:
        """Check each requirement in its own call on its chunks; join the statuses in their order.

        A failed search raises CodeSearchError. A failed check call raises the LLM's error; the
        answers saved before it are taken from the cache when the run is sent again.
        """
        code_selection = self.get_code_search().select_code(requirements)
        statuses: list[RequirementStatus] = []
        reviewer_text_reports: list[str] = []
        cache_keys: list[str] = []
        made_call_count_before = self.made_call_count
        cached_answer_count_before = self.cached_answer_count
        for requirement in requirements:
            found_chunks = code_selection.found_chunks_by_requirement[requirement.req_id]
            answer, cache_key = self.check_one_requirement(
                requirement, found_chunks, content_hash, check_cache, code_selection.model_name
            )
            statuses.extend(answer.statuses)
            cache_keys.append(cache_key)
            for report in choose_reviewer_text_reports(answer.undocumented_behaviour):
                # Text that addresses the model sits in one chunk, which several requirements
                # may share: the comment names it once.
                if report not in reviewer_text_reports:
                    reviewer_text_reports.append(report)
        has_made_calls = self.made_call_count > made_call_count_before
        has_cached_answers = self.cached_answer_count > cached_answer_count_before
        return RetrievedCodeResult(
            check_result=CheckResult(
                statuses=statuses, undocumented_behaviour=reviewer_text_reports
            ),
            cache_key=join_cache_keys(cache_keys),
            from_cache=has_cached_answers and not has_made_calls,
            code_selection=make_selection_record(code_selection),
        )

    def check_one_requirement(
        self,
        requirement: Requirement,
        found_chunks: Sequence[FoundChunk],
        content_hash: str,
        check_cache: CheckCache,
        search_model: str,
    ) -> tuple[CheckResult, str]:
        """Return the checked answer for one requirement and its cache key: cached, or one call."""
        code_diff = format_chunks_as_diff(order_for_reading(found_chunks))
        key = make_check_cache_key(
            tenant_id=self.tenant_id,
            content_hash=content_hash,
            requirements=[requirement],
            diff=code_diff,
            extraction_prompt_version=EXTRACTION_PROMPT_VERSION,
            check_prompt_version=RETRIEVED_CODE_PROMPT_VERSION,
            provider=self.llm_client.provider,
            model=self.llm_client.model,
            code_search_model=search_model,
        )
        if not found_chunks:
            logger.info("run %s: %s: no code to check it on", self.run_id, requirement.req_id)
            missing = RequirementStatus(
                req_id=requirement.req_id, status="MISSING", reason=NO_CODE_REASON
            )
            return CheckResult(statuses=[missing], undocumented_behaviour=[]), key.cache_key

        cached_answer = check_cache.load_check_result(self.tenant_id, key)
        if cached_answer is not None:
            self.cached_answer_count += 1
            return cached_answer, key.cache_key
        answer = check_pr(
            [requirement],
            code_diff,
            self.llm_client,
            prompt_version=RETRIEVED_CODE_PROMPT_VERSION,
            run_id=self.run_id,
            run_entries=self.run_entries,
            ledger=self.ledger,
        )
        self.made_call_count += 1
        try:
            check_cache.save_check_result(self.tenant_id, key, answer)
        except StorageWriteError:
            # The answer is paid for: the run goes on, and a run sent again pays for it once more.
            logger.warning(
                "run %s: could not save the answer of %s",
                self.run_id,
                requirement.req_id,
                exc_info=True,
            )
        return answer, key.cache_key

    def close(self) -> None:
        """Write the embedding ledger entries of this run and close the search embedders, once."""
        if self.is_closed:
            return
        self.is_closed = True
        for accounted_embedder in self.accounted_embedders:
            try:
                accounted_embedder.write_ledger_entry(
                    run_entries=self.run_entries, ledger=self.ledger
                )
            # The embeddings are paid for and the answers are ready: one lost entry must not stop
            # the other entry, the closing of the HTTP clients or the PR comment.
            except Exception:
                logger.exception(
                    "run %s: no ledger entry for the embeddings of %s (%s input tokens)",
                    self.run_id,
                    accounted_embedder.model_name,
                    accounted_embedder.input_tokens,
                )
        if self.search_embedders is not None:
            try:
                self.search_embedders.close()
            # The same reason: a connection that fails to close must not cost the paid answers.
            except Exception:
                logger.exception("run %s: could not close the search embedders", self.run_id)
