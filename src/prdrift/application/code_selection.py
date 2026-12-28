"""The code of each requirement: its k nearest chunks of the PR, as the retrieval gate measured it.

A PR over the size cap cannot be sent whole, so each requirement gets only the chunks of the PR's
code that are nearest to its search query (ADR-0025): the English text with code keywords
(search_queries.py), embedded by the query embedder of the code search mode, against the chunks of
the head commit, embedded as "path :: symbol" and code (pull_request_chunks.py). k is
PRDRIFT_CHUNKS_PER_REQUIREMENT, 20 by default; dense search only.

The selection is the same for the same inputs: a stable ranking where a chunk with changed lines
wins a tie. It keeps the chunks with their text for the prompt, and make_selection_record() gives
the run history only hashes, places and scores, never code (PRD NFR-7).

No similarity threshold decides anything here. A gold chunk scored 0.09-0.14 in the held-out set
when its function is long, so a low score does not mean "no related code" (DRIFT-51 measures a
threshold first).
"""

import logging
from collections.abc import Sequence
from itertools import batched

from pydantic import BaseModel

from prdrift.application.embedder import (
    BadVectorError,
    EmbeddingServiceError,
    SearchEmbedders,
    VectorSizeError,
    check_vectors,
)
from prdrift.application.pull_request_chunks import (
    DEFAULT_EMBEDDING_BATCH_SIZE,
    FoundChunk,
    PullRequestCodeIndex,
    embed_pull_request_chunks,
)
from prdrift.application.search_queries import CodeSearchError, SearchQueryMaker, make_short_reason
from prdrift.domain.code_chunks import (
    PullRequestChunk,
    count_utf8_bytes,
    cut_to_utf8_bytes,
    make_search_text,
)
from prdrift.domain.models import Requirement
from prdrift.domain.snapshot import compute_sha256

logger = logging.getLogger(__name__)

# What an embedder raises when it gives no usable vectors: the service failed, or its answer is
# broken. Both end the search; the run fails and can be sent again (ADR-0023 point 4).
EMBEDDING_ERRORS = (EmbeddingServiceError, BadVectorError, VectorSizeError)


class CodeSelection(BaseModel, frozen=True):
    """The chunks found for each requirement, the nearest first, and the model that found them."""

    # By req_id, in the order of the requirements; a PR without chunks gives empty lists.
    found_chunks_by_requirement: dict[str, list[FoundChunk]]
    # The search model, so a selection of one mode is never taken for one of the other.
    model_name: str


class SelectedChunkRecord(BaseModel, frozen=True):
    """One selected chunk as the run history keeps it: where it is and its score, not its code."""

    # sha256 of the chunk's search text: the same chunk in two runs has the same hash.
    chunk_hash: str
    path: str
    start_line: int
    end_line: int
    has_changed_lines: bool
    similarity: float


def hash_chunk(pull_request_chunk: PullRequestChunk) -> str:
    """Return the sha256 of the text a chunk is embedded as: its id in the run history."""
    return compute_sha256(make_search_text(pull_request_chunk.chunk).encode("utf-8"))


def select_code_for_requirements(
    requirements: Sequence[Requirement],
    pull_request_chunks: Sequence[PullRequestChunk],
    search_embedders: SearchEmbedders,
    search_query_maker: SearchQueryMaker,
    chunks_per_requirement: int,
) -> CodeSelection:
    """Return the chunks_per_requirement nearest chunks for each requirement.

    A PR with no chunks makes no LLM call and embeds nothing: there is no code to choose from.
    Each chunk and each distinct search query is embedded once, so two requirements that share a
    chunk or a text cost nothing extra. A failed rewrite call or embedder raises CodeSearchError.
    """
    code_search = PullRequestCodeSearch(
        pull_request_chunks, search_embedders, search_query_maker, chunks_per_requirement
    )
    return code_search.select_code(requirements)


class PullRequestCodeSearch:
    """The code of one PR, searched for one list of requirements or several.

    The webhook checks a PR against every linked document, each with its own list, and the PR's
    code is the same for all of them: it is embedded once, when the first list needs it, and kept
    in memory for the rest of the run only (PRD OQ-11).
    """

    def __init__(
        self,
        pull_request_chunks: Sequence[PullRequestChunk],
        search_embedders: SearchEmbedders,
        search_query_maker: SearchQueryMaker,
        chunks_per_requirement: int,
    ) -> None:
        if chunks_per_requirement < 1:
            raise ValueError(
                f"chunks_per_requirement must be at least 1, got {chunks_per_requirement}"
            )
        self.pull_request_chunks = list(pull_request_chunks)
        self.search_embedders = search_embedders
        self.search_query_maker = search_query_maker
        self.chunks_per_requirement = chunks_per_requirement
        # None until the first list of requirements needs the code.
        self.code_index: PullRequestCodeIndex | None = None

    def select_code(self, requirements: Sequence[Requirement]) -> CodeSelection:
        """Return the nearest chunks for each requirement; a failure raises CodeSearchError.

        The search queries come first: a failed rewrite call or query embedder then costs no
        embedding of the PR's code, which is the larger part of the free daily allowance.
        """
        model_name = self.search_embedders.query_embedder.model_name
        if not requirements or not self.pull_request_chunks:
            logger.info(
                "Code selection: %d requirements, %d chunks: nothing to search",
                len(requirements),
                len(self.pull_request_chunks),
            )
            return CodeSelection(
                found_chunks_by_requirement={
                    requirement.req_id: [] for requirement in requirements
                },
                model_name=model_name,
            )

        search_queries = self.search_query_maker.make_search_queries(
            [requirement.text for requirement in requirements]
        )
        query_vectors = embed_search_queries(list(search_queries.values()), self.search_embedders)
        if self.code_index is None:
            self.code_index = embed_chunks_for_search(
                self.pull_request_chunks, self.search_embedders
            )
        found_chunks_by_requirement = {
            requirement.req_id: self.code_index.find_nearest(
                query_vectors[search_queries[requirement.text]],
                self.chunks_per_requirement,
                model_name,
            )
            for requirement in requirements
        }
        logger.info(
            "Code selection: up to %d of %d chunks for each of %d requirements with %s",
            self.chunks_per_requirement,
            len(self.pull_request_chunks),
            len(requirements),
            model_name,
        )
        return CodeSelection(
            found_chunks_by_requirement=found_chunks_by_requirement, model_name=model_name
        )


def make_embedding_search_error(
    problem: str, error: EmbeddingServiceError | BadVectorError | VectorSizeError
) -> CodeSearchError:
    """Return the CodeSearchError of a failed embedder: the full text and the public one."""
    if isinstance(error, EmbeddingServiceError):
        public_reason = error.public_reason
    else:
        public_reason = "the embedding service sent vectors that cannot be used"
    return CodeSearchError(
        f"{problem}: {make_short_reason(error)}", public_reason=f"{problem}: {public_reason}"
    )


def embed_chunks_for_search(
    pull_request_chunks: Sequence[PullRequestChunk], search_embedders: SearchEmbedders
) -> PullRequestCodeIndex:
    """Return the chunks embedded by the passage embedder; a failure raises CodeSearchError."""
    passage_embedder = search_embedders.passage_embedder
    try:
        return embed_pull_request_chunks(pull_request_chunks, passage_embedder)
    except EMBEDDING_ERRORS as error:
        problem = f"the PR's code could not be embedded ({passage_embedder.model_name})"
        raise make_embedding_search_error(problem, error) from error


def fit_query_to_embedder(search_query: str, max_text_bytes: int | None) -> str:
    """Return the query cut to the bytes the query embedder reads; unchanged when it fits.

    The query is the cached LLM answer, so a query the embedder refuses would fail every later run
    of its requirement too. Cutting it keeps the requirement searchable; the WARNING shows it.
    """
    if max_text_bytes is None:
        return search_query
    query_bytes = count_utf8_bytes(search_query)
    if query_bytes <= max_text_bytes:
        return search_query
    # Sizes only: the query is built from a customer's requirement.
    logger.warning(
        "A search query of %d UTF-8 bytes is cut to the %d bytes the query embedder reads",
        query_bytes,
        max_text_bytes,
    )
    return cut_to_utf8_bytes(search_query, max_text_bytes)


def embed_search_queries(
    search_queries: Sequence[str], search_embedders: SearchEmbedders
) -> dict[str, list[float]]:
    """Return the vector of every distinct search query; a failure raises CodeSearchError.

    The vectors are keyed by the query as given, also when a too-long query was embedded cut.
    """
    query_embedder = search_embedders.query_embedder
    # dict.fromkeys drops repeated queries: two requirements with one text are embedded once.
    distinct_queries = list(dict.fromkeys(search_queries))
    vector_by_query: dict[str, list[float]] = {}
    try:
        for batch in batched(distinct_queries, DEFAULT_EMBEDDING_BATCH_SIZE):
            texts_to_embed = [
                fit_query_to_embedder(search_query, query_embedder.max_text_bytes)
                for search_query in batch
            ]
            vectors = query_embedder.embed(texts_to_embed)
            check_vectors(
                vectors, len(batch), query_embedder.vector_size, query_embedder.model_name
            )
            vector_by_query.update(zip(batch, vectors, strict=True))
    except EMBEDDING_ERRORS as error:
        problem = f"the search queries could not be embedded ({query_embedder.model_name})"
        raise make_embedding_search_error(problem, error) from error
    return vector_by_query


def make_chunk_record(found_chunk: FoundChunk) -> SelectedChunkRecord:
    """Return one found chunk as the run history keeps it: its hash, place and score, no code."""
    pull_request_chunk = found_chunk.pull_request_chunk
    return SelectedChunkRecord(
        chunk_hash=hash_chunk(pull_request_chunk),
        path=pull_request_chunk.chunk.path,
        start_line=pull_request_chunk.chunk.start_line,
        end_line=pull_request_chunk.chunk.end_line,
        has_changed_lines=pull_request_chunk.has_changed_lines,
        similarity=found_chunk.similarity,
    )


def make_selection_record(code_selection: CodeSelection) -> dict[str, list[SelectedChunkRecord]]:
    """Return the selection as the run history keeps it, by req_id: no code text (NFR-7)."""
    selection_record: dict[str, list[SelectedChunkRecord]] = {}
    for req_id, found_chunks in code_selection.found_chunks_by_requirement.items():
        selection_record[req_id] = [make_chunk_record(found_chunk) for found_chunk in found_chunks]
    return selection_record
