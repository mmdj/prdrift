"""The code of one PR as chunks, embedded and searched in memory for one run (PRD F-10, OQ-11).

Only the files the PR changed are cut, at the head commit, and the chunks that hold a changed line
are marked, so retrieval can prefer them. The chunks, their text and their vectors live in this
run's memory only and are never written anywhere (PRD OQ-11, owner decision 2026-12-04): nothing
of the client's code is stored. The price is embedding the PR's code again in every run;
experiments/pull_request_chunk_timing.py measures it.
"""

import logging
from collections import Counter
from collections.abc import Callable, Sequence
from itertools import batched

from pydantic import BaseModel

from prdrift.application.code_chunker import CodeChunker
from prdrift.application.diff_source import UnusableFileError
from prdrift.application.embedder import (
    Embedder,
    check_vectors,
    cosine_similarity,
    rank_by_similarity,
)
from prdrift.domain.code_chunks import PullRequestChunk, make_search_text, mark_changed_chunks
from prdrift.domain.diff import ChangedFile, DroppedFile
from prdrift.domain.secret_filter import SecretKind, is_secret_store_change, mask_secrets

logger = logging.getLogger(__name__)

# Takes a path in the repository and returns the file's text at the PR's head commit, or None
# when the file is not there. It may raise UnusableFileError, for example for a file that is not
# UTF-8 text or has a path we do not read.
HeadFileReader = Callable[[str], str | None]

# Texts per embed() call. A batch bounds the memory of one call and lets a long run log progress;
# the adapters split a batch further when their own limit is lower (Cloudflare: ADR-0023).
DEFAULT_EMBEDDING_BATCH_SIZE = 32

# A NUL character never appears in source text, but in nearly every binary file.
NUL_CHARACTER = "\x00"


class ChunkedPullRequest(BaseModel, frozen=True):
    """The chunks of a PR's changed files and how many secret values were masked in them."""

    pull_request_chunks: list[PullRequestChunk]
    # Per kind, for the run history and the comment's "N secrets were masked" note; never a value
    # or a position (PRD NFR-6).
    masked_secret_counts: dict[SecretKind, int]
    # Changed files that should have been read but could not be, at the head commit: a requirement
    # not found may sit in them, so it is NOT_VERIFIED, not MISSING (ADR-0015).
    unread_files: list[DroppedFile]


class FoundChunk(BaseModel, frozen=True):
    """One chunk a search returned, with its similarity to the question."""

    pull_request_chunk: PullRequestChunk
    # Cosine similarity, from -1.0 to 1.0: 1.0 is the same direction.
    similarity: float


def chunk_pull_request(
    changed_files: Sequence[ChangedFile],
    read_head_file: HeadFileReader,
    chunk_file: CodeChunker,
) -> ChunkedPullRequest:
    """Return the chunks of the changed files that are text at the head commit, in file order.

    The caller passes the files left after ignored_paths and the noise filter (ADR-0015), so only
    those are read. A deleted file and a binary file give no chunks. A file that is gone or
    unusable at the head gives none either and is returned in unread_files: never an error, because
    the rest of the PR can still be checked, but what it may hold is not known.
    The secret filter runs before the cut (PRD NFR-6): a secret-store file is never read, and the
    secret values of the others are masked line for line, so no chunk holds a secret and the
    changed-line ranges still point to the right lines. The masked values are counted in the
    whole file, also on lines the PR did not change: they are masked in every chunk all the same.
    """
    pull_request_chunks: list[PullRequestChunk] = []
    chunked_file_count = 0
    masked_counts: Counter[SecretKind] = Counter()
    unread_files: list[DroppedFile] = []
    for changed_file in changed_files:
        if is_secret_store_change(changed_file):
            logger.info("%s: a secret store, not read and not chunked", changed_file.path)
            continue
        if not has_text_to_chunk(changed_file):
            continue
        text = read_head_text(changed_file, read_head_file)
        if text is None:
            unread_files.append(DroppedFile(path=changed_file.path, reason="unreadable_at_head"))
            continue
        masked_text = mask_secrets(text)
        masked_counts.update(masked_text.masked_counts)
        chunks = chunk_file(changed_file.path, masked_text.text)
        pull_request_chunks.extend(mark_changed_chunks(chunks, changed_file.changed_line_ranges))
        chunked_file_count += 1
    changed_chunk_count = sum(chunk.has_changed_lines for chunk in pull_request_chunks)
    logger.info(
        "PR code: %d chunks (%d with changed lines) from %d of %d changed files",
        len(pull_request_chunks),
        changed_chunk_count,
        chunked_file_count,
        len(changed_files),
    )
    if masked_counts:
        # Counts only: a secret value is never logged.
        logger.info("PR code: secret values masked before chunking: %s", dict(masked_counts))
    return ChunkedPullRequest(
        pull_request_chunks=pull_request_chunks,
        masked_secret_counts=dict(masked_counts),
        unread_files=unread_files,
    )


def has_text_to_chunk(changed_file: ChangedFile) -> bool:
    """Say whether the file has text at the head commit: a deleted or binary file has none."""
    if changed_file.change_kind == "deleted":
        logger.debug("%s: deleted by the PR, nothing to chunk", changed_file.path)
        return False
    if changed_file.is_binary:
        logger.debug("%s: binary, nothing to chunk", changed_file.path)
        return False
    return True


def read_head_text(changed_file: ChangedFile, read_head_file: HeadFileReader) -> str | None:
    """Return the head text of a file that should have text, or None when it cannot be read."""
    try:
        text = read_head_file(changed_file.path)
    except UnusableFileError as error:
        logger.warning("%s: not chunked: %s", changed_file.path, error)
        return None
    if text is None:
        logger.warning("%s: changed by the PR but not found at its head commit", changed_file.path)
        return None
    if NUL_CHARACTER in text:
        logger.debug("%s: holds a NUL character, read as binary", changed_file.path)
        return None
    return text


class PullRequestCodeIndex:
    """The embedded chunks of one PR, searched in memory; it is never stored.

    Chunks with changed lines come first in the list, and rank_by_similarity() keeps the list
    order for equal similarities, so a changed chunk wins every tie. The index keeps the name of
    the model its vectors come from: Qwen3 and voyage-4 both give 1024 numbers, so the size check
    alone would let a question of one model be compared with chunks of the other.
    """

    def __init__(
        self,
        pull_request_chunks: Sequence[PullRequestChunk],
        vectors: Sequence[Sequence[float]],
        model_name: str,
    ) -> None:
        if len(pull_request_chunks) != len(vectors):
            raise ValueError(
                f"got {len(pull_request_chunks)} chunks but {len(vectors)} vectors; "
                "every chunk needs exactly one vector"
            )
        # sorted() is stable: inside each group the chunks keep their file order.
        order = sorted(
            range(len(pull_request_chunks)),
            key=lambda index: not pull_request_chunks[index].has_changed_lines,
        )
        self.model_name = model_name
        self.pull_request_chunks = [pull_request_chunks[index] for index in order]
        self.vectors = [list(vectors[index]) for index in order]

    def find_nearest(
        self, query_vector: Sequence[float], limit: int, query_model_name: str
    ) -> list[FoundChunk]:
        """Return up to limit chunks, the most similar first; a changed chunk wins a tie.

        query_model_name is the model that embedded the question; another model than the
        chunks' is refused, because their vectors cannot be compared.
        """
        if limit < 1:
            raise ValueError(f"limit must be at least 1, got {limit}")
        if query_model_name != self.model_name:
            raise ValueError(
                f"cannot compare a question embedded with {query_model_name} with chunks "
                f"embedded with {self.model_name}"
            )
        if not self.vectors:
            return []
        nearest_indexes = rank_by_similarity(query_vector, self.vectors)[:limit]
        return [
            FoundChunk(
                pull_request_chunk=self.pull_request_chunks[index],
                similarity=cosine_similarity(query_vector, self.vectors[index]),
            )
            for index in nearest_indexes
        ]


def embed_pull_request_chunks(
    pull_request_chunks: Sequence[PullRequestChunk],
    embedder: Embedder,
    batch_size: int = DEFAULT_EMBEDDING_BATCH_SIZE,
) -> PullRequestCodeIndex:
    """Return the chunks with their vectors in an index; every distinct text is embedded once.

    A chunk is embedded as its search text: a "path :: symbol" line, then its code, the format the
    retrieval gate measured (ADR-0025, decision 3). The same search text twice (two equal windows
    of one file) costs one embedding. A PR with no chunks calls the embedder not at all. The
    embedder should embed in its "passage" role where the model has roles: a chunk is what a
    question is matched against.
    """
    if batch_size < 1:
        raise ValueError(f"batch_size must be at least 1, got {batch_size}")
    search_texts = [make_search_text(chunk.chunk) for chunk in pull_request_chunks]
    # dict.fromkeys keeps the first position of every text and drops repeats.
    distinct_texts = list(dict.fromkeys(search_texts))
    vector_by_text: dict[str, list[float]] = {}
    for batch in batched(distinct_texts, batch_size):
        vectors = embedder.embed(batch)
        check_vectors(vectors, len(batch), embedder.vector_size, embedder.model_name)
        vector_by_text.update(zip(batch, vectors, strict=True))
        logger.debug("PR code: %d of %d texts embedded", len(vector_by_text), len(distinct_texts))
    if pull_request_chunks:
        logger.info(
            "PR code: %d chunks embedded as %d distinct texts with %s",
            len(pull_request_chunks),
            len(distinct_texts),
            embedder.model_name,
        )
    return PullRequestCodeIndex(
        pull_request_chunks,
        [vector_by_text[search_text] for search_text in search_texts],
        embedder.model_name,
    )
