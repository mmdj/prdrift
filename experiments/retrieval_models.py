"""Models the retrieval gate experiments compare beside the PRDrift adapters (retrieval gate method).

- VoyageEmbedder: the Voyage AI embedding API (voyage-code-4, voyage-4); the key is read from
  VOYAGE_API_KEY in .env. Code sent here leaves the machine. The account has no payment method,
  so its free tier allows 3 requests and 10,000 tokens a minute: batches are cut by an estimate of
  their tokens, requests are spaced by RequestPacer, and an HTTP 429 is waited out and retried.
  The waits are counted apart, so the measured embedding time leaves them out.
- InstructedQueryEmbedder: puts a task line before every query, as Qwen3-Embedding expects
  ("Instruct: ...\\nQuery:..."); chunks are embedded without it.
- VoyageReranker: Voyage rerank-3 reads a query and a chunk together and gives a score (same key and
  pacer as the embedder; the code it scores leaves the machine). It is not part of the chosen
  method (ADR-0025) and stays for a possible audit of a whole repository. rerank_top() reorders the
  top of a ranking by those scores. Scores are saved, keyed by model, its settings, query and
  chunk, with the seconds each one took, so a rerun scores nothing twice.

Experiment code only: nothing in src/ imports it.
"""

import logging
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import httpx

from experiments.json_lines import append_json_line, read_json_lines
from prdrift.adapters.retrieval.cloudflare_embedder import QWEN3_QUERY_INSTRUCTION
from prdrift.application.embedder import Embedder
from prdrift.domain.snapshot import compute_sha256

logger = logging.getLogger(__name__)

VOYAGE_API_KEY_VARIABLE = "VOYAGE_API_KEY"
VOYAGE_EMBEDDINGS_URL = "https://api.voyageai.com/v1/embeddings"
VOYAGE_RERANK_URL = "https://api.voyageai.com/v1/rerank"
# Our model names: the prefix says the model runs at Voyage, as "cloudflare:" does for Cloudflare.
VOYAGE_MODEL_PREFIX = "voyage:"
VOYAGE_BATCH_SIZE = 32
VOYAGE_TIMEOUT_SECONDS = 60.0


@dataclass(frozen=True)
class VoyageLimits:
    """How fast one Voyage account may send: the pause between requests and the tokens of one."""

    seconds_between_requests: float
    # Estimated with estimate_tokens(), which counts code high.
    max_tokens_per_request: int


# Free tier (no payment method on the account): 3 requests and 10,000 tokens a minute. One second
# over 60 / 3, so clock jitter never puts a fourth request into the same minute; a request carries
# a third of the minute's tokens, so three in a row fit the minute.
VOYAGE_FREE_TIER = VoyageLimits(
    seconds_between_requests=60 / 3 + 1, max_tokens_per_request=10_000 // 3
)
# Usage tier 1 (a payment method on the account): 2,000 requests and 8,000,000 tokens a minute for
# voyage-4 and voyage-code-4 (MongoDB docs, 2026-12-12). Requests go one at a time and take about
# a second each, so half the request limit and 30,000 estimated tokens a request stay far under
# both limits; a 429 is still waited out.
VOYAGE_TIER_1 = VoyageLimits(seconds_between_requests=60 / 1000, max_tokens_per_request=30_000)
VOYAGE_TIERS = {"free": VOYAGE_FREE_TIER, "tier-1": VOYAGE_TIER_1}
# One rough token estimate for every experiment (Voyage batches, price columns): code averages
# about 3 characters a token. Voyage counts with its own tokenizer; a low guess there costs only
# an HTTP 429, which is waited out and retried.
CHARACTERS_PER_TOKEN = 3
VOYAGE_RETRY_LIMIT = 5
VOYAGE_RETRY_WAIT_SECONDS = 60.0

QWEN3_EMBEDDING_MODEL = "Qwen/Qwen3-Embedding-0.6B"
# The task line Qwen3-Embedding puts before a query; chunks get none (its model card). The same
# line goes to Qwen3 on Cloudflare, so local and Cloudflare vectors are made alike.
QUERY_INSTRUCTIONS = {QWEN3_EMBEDDING_MODEL: QWEN3_QUERY_INSTRUCTION}

# rerank-3, not rerank-2.5: on 2026-12-11 Voyage gave free tokens (200 million an account) only
# to rerank-3 and rerank-3-lite, and this account has no payment method.
VOYAGE_RERANKER_MODEL = "voyage:rerank-3"
# How deep a reranker reads into a ranking: the chunks after it keep their places.
RERANK_DEPTH = 30
RERANK_SCORES_DIR = Path("experiments/results/rerank_scores")


def estimate_tokens(text: str) -> int:
    """Return a rough token count of a text, from its length (at least 1)."""
    return max(1, len(text) // CHARACTERS_PER_TOKEN)


def split_into_batches(
    texts: Sequence[str], max_count: int, max_tokens: int, tokens_added_per_text: int = 0
) -> list[list[str]]:
    """Cut texts into batches of at most max_count texts and max_tokens estimated tokens.

    tokens_added_per_text counts what the API adds to every text: a reranker is billed the query
    once per document. A text that alone is over max_tokens goes in a batch of its own: the API,
    not this estimate, decides whether it is too long.
    """
    batches: list[list[str]] = []
    batch: list[str] = []
    batch_tokens = 0
    for text in texts:
        tokens = estimate_tokens(text) + tokens_added_per_text
        if batch and (len(batch) == max_count or batch_tokens + tokens > max_tokens):
            batches.append(batch)
            batch = []
            batch_tokens = 0
        batch.append(text)
        batch_tokens += tokens
    if batch:
        batches.append(batch)
    return batches


class RequestPacer:
    """Keeps requests a set number of seconds apart and counts the seconds spent waiting."""

    def __init__(
        self,
        seconds_between_requests: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.seconds_between_requests = seconds_between_requests
        self.clock = clock
        self.sleep = sleep
        self.last_request_at: float | None = None
        self.waited_seconds = 0.0

    def wait(self, seconds: float) -> None:
        """Sleep and count the seconds, so timings can leave them out."""
        self.sleep(seconds)
        self.waited_seconds += seconds

    def wait_turn(self) -> None:
        """Sleep until the next request is allowed, then mark it as sent now."""
        if self.last_request_at is not None:
            seconds_left = self.last_request_at + self.seconds_between_requests - self.clock()
            if seconds_left > 0:
                self.wait(seconds_left)
        self.last_request_at = self.clock()


# One pacer per tier for the whole run: both roles, both Voyage models and the reranker share one
# account's limit.
SHARED_PACERS: dict[VoyageLimits, RequestPacer] = {}


def get_shared_pacer(limits: VoyageLimits) -> RequestPacer:
    """Return the one pacer of the run for these account limits, made on first use."""
    if limits not in SHARED_PACERS:
        SHARED_PACERS[limits] = RequestPacer(limits.seconds_between_requests)
    return SHARED_PACERS[limits]


def read_retry_after(response: httpx.Response) -> float:
    """Return the seconds a 429 answer asks to wait, or one minute when it does not say."""
    try:
        return float(response.headers["Retry-After"])
    except KeyError, ValueError:
        return VOYAGE_RETRY_WAIT_SECONDS


def post_to_voyage(
    client: httpx.Client,
    url: str,
    api_key: str,
    payload: dict[str, object],
    pacer: RequestPacer,
    api_model: str,
) -> httpx.Response:
    """Send one request in its turn; wait out an HTTP 429 and try again a few times."""
    for attempt in range(1, VOYAGE_RETRY_LIMIT + 1):
        pacer.wait_turn()
        response = client.post(url, headers={"Authorization": f"Bearer {api_key}"}, json=payload)
        if response.status_code != httpx.codes.TOO_MANY_REQUESTS:
            break
        if attempt == VOYAGE_RETRY_LIMIT:
            # The last try failed too: waiting again would only delay the error.
            break
        seconds = read_retry_after(response)
        logger.warning("Voyage %s: rate limited, waiting %.0f s", api_model, seconds)
        pacer.wait(seconds)
    # The body names the problem (a bad key, a too-long input); the key is never in it.
    if response.status_code != httpx.codes.OK:
        raise RuntimeError(
            f"Voyage {api_model}: HTTP {response.status_code}: {response.text[:200]}"
        )
    return response


class VoyageEmbedder(Embedder):
    """Turns texts into vectors with the Voyage AI API, as documents or as queries."""

    provider = "voyage"

    def __init__(
        self,
        api_key: str,
        model_name: str,
        input_type: str,
        client: httpx.Client | None = None,
        pacer: RequestPacer | None = None,
        limits: VoyageLimits = VOYAGE_FREE_TIER,
    ) -> None:
        if not model_name.startswith(VOYAGE_MODEL_PREFIX):
            raise ValueError(f"a Voyage model name starts with {VOYAGE_MODEL_PREFIX!r}")
        if input_type not in ("document", "query"):
            raise ValueError(f"input_type must be 'document' or 'query', got {input_type!r}")
        self.model_name = model_name
        self.api_model = model_name.removeprefix(VOYAGE_MODEL_PREFIX)
        self.input_type = input_type
        self.api_key = api_key
        self.client = client or httpx.Client(timeout=VOYAGE_TIMEOUT_SECONDS)
        self.limits = limits
        self.pacer = pacer or get_shared_pacer(limits)
        self.size: int | None = None

    @property
    def waited_seconds(self) -> float:
        """Return the seconds spent waiting for the rate limit so far (shared pacer)."""
        return self.pacer.waited_seconds

    @property
    def model_revision(self) -> str:
        """Return the API model name: Voyage gives a new name to new weights."""
        return self.api_model

    @property
    def vector_size(self) -> int:
        """Return the size seen in the last answer; 1024, the API default, before any call."""
        return self.size or 1024

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one vector per text, sent in batches; an HTTP error stops the whole call."""
        vectors: list[list[float]] = []
        batches = split_into_batches(texts, VOYAGE_BATCH_SIZE, self.limits.max_tokens_per_request)
        for number, batch in enumerate(batches, start=1):
            logger.info("Voyage %s: batch %d of %d", self.api_model, number, len(batches))
            response = self.post_batch(batch)
            rows = sorted(response.json()["data"], key=lambda row: row["index"])
            if len(rows) != len(batch):
                raise RuntimeError(
                    f"Voyage {self.api_model}: {len(rows)} vectors for {len(batch)} texts"
                )
            vectors.extend([float(value) for value in row["embedding"]] for row in rows)
        if vectors:
            self.size = len(vectors[0])
        return vectors

    def post_batch(self, batch: list[str]) -> httpx.Response:
        """Send one batch of texts to the embeddings endpoint."""
        payload: dict[str, object] = {
            "input": batch,
            "model": self.api_model,
            "input_type": self.input_type,
        }
        return post_to_voyage(
            self.client, VOYAGE_EMBEDDINGS_URL, self.api_key, payload, self.pacer, self.api_model
        )

    def close(self) -> None:
        """Close the HTTP client."""
        self.client.close()


class InstructedQueryEmbedder(Embedder):
    """Wraps an embedder and puts "Instruct: {task}\\nQuery:" before every text it embeds."""

    def __init__(self, embedder: Embedder, instruction: str) -> None:
        self.embedder = embedder
        self.instruction = instruction
        self.provider = embedder.provider
        self.model_name = embedder.model_name

    @property
    def model_revision(self) -> str:
        """Return the revision of the wrapped model."""
        return self.embedder.model_revision

    @property
    def vector_size(self) -> int:
        """Return the vector size of the wrapped model."""
        return self.embedder.vector_size

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed every text with the task line in front of it."""
        return self.embedder.embed(
            [f"Instruct: {self.instruction}\nQuery:{text}" for text in texts]
        )


class Reranker(Protocol):
    """Anything that scores how well each document answers a query; higher is better."""

    model_name: str

    @property
    def settings(self) -> str:
        """Return everything besides the name that changes a score (revision, format, limits)."""
        ...

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        """Return one score per document, in input order."""
        ...


class VoyageReranker:
    """Voyage rerank-3: the API scores every (query, document) pair on its own, from 0 to 1."""

    def __init__(
        self,
        api_key: str,
        model_name: str = VOYAGE_RERANKER_MODEL,
        client: httpx.Client | None = None,
        pacer: RequestPacer | None = None,
        limits: VoyageLimits = VOYAGE_FREE_TIER,
    ) -> None:
        if not model_name.startswith(VOYAGE_MODEL_PREFIX):
            raise ValueError(f"a Voyage model name starts with {VOYAGE_MODEL_PREFIX!r}")
        self.model_name = model_name
        self.api_model = model_name.removeprefix(VOYAGE_MODEL_PREFIX)
        self.api_key = api_key
        self.client = client or httpx.Client(timeout=VOYAGE_TIMEOUT_SECONDS)
        self.limits = limits
        self.pacer = pacer or get_shared_pacer(limits)

    @property
    def settings(self) -> str:
        """Return the API model name: Voyage gives a new name to new weights."""
        return self.api_model

    @property
    def waited_seconds(self) -> float:
        """Return the seconds spent waiting for the rate limit so far (shared pacer)."""
        return self.pacer.waited_seconds

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        """Return one score per document, sent in batches that fit the account's token limit.

        The scores of different batches can be compared: each pair is scored on its own.
        """
        # Voyage bills the query once per document, so it counts against every document.
        batches = split_into_batches(
            documents,
            len(documents) or 1,
            self.limits.max_tokens_per_request,
            tokens_added_per_text=estimate_tokens(query),
        )
        scores: list[float] = []
        for batch in batches:
            payload: dict[str, object] = {
                "query": query,
                "documents": batch,
                "model": self.api_model,
            }
            response = post_to_voyage(
                self.client, VOYAGE_RERANK_URL, self.api_key, payload, self.pacer, self.api_model
            )
            score_by_index = {
                row["index"]: float(row["relevance_score"]) for row in response.json()["data"]
            }
            if sorted(score_by_index) != list(range(len(batch))):
                raise RuntimeError(
                    f"Voyage {self.api_model}: {len(score_by_index)} scores for {len(batch)} documents"
                )
            scores.extend(score_by_index[index] for index in range(len(batch)))
        return scores


def count_reranker_waits(reranker: Reranker) -> float:
    """Return the seconds a reranker has spent waiting for a rate limit (0 for the others)."""
    if isinstance(reranker, VoyageReranker):
        return reranker.waited_seconds
    return 0.0


def make_safe_file_part(name: str) -> str:
    """Return a name that is safe in a Windows file name: every run of other characters becomes "_".

    A ":" must never reach a file name: on Windows (NTFS) "voyage:rerank-3.jsonl" does not
    create that file but a hidden stream "rerank-3.jsonl" inside an empty file "voyage".
    Not make_safe_file_name from local_files: its "-" would rename every saved vector cache file.
    """
    return re.sub(r"[^A-Za-z0-9.-]+", "_", name)


def hash_pair(model_name: str, settings: str, query: str, document: str) -> str:
    """Return the key of one saved reranker score: the reranker, its settings and the pair."""
    # A NUL line between the parts: no query or code text holds one, so two pairs never merge.
    content = f"{model_name}\n\0\n{settings}\n\0\n{query}\n\0\n{document}"
    return compute_sha256(content.encode("utf-8"))


@dataclass
class RerankScores:
    """The saved scores of one reranker, read once and appended to as new pairs are scored.

    Every new score is saved with the seconds it took (its batch's time shared out evenly), so
    the reranker's own cost can be reported from saved scores too.
    """

    reranker: Reranker
    directory: Path = RERANK_SCORES_DIR
    scores_by_key: dict[str, float] = field(default_factory=dict)
    seconds_by_key: dict[str, float] = field(default_factory=dict)
    is_loaded: bool = False
    clock: Callable[[], float] = time.perf_counter

    @property
    def path(self) -> Path:
        """Return the file of this reranker's scores."""
        return self.directory / f"{make_safe_file_part(self.reranker.model_name)}.jsonl"

    def make_key(self, query: str, document: str) -> str:
        """Return the key of one pair for this reranker and its settings."""
        return hash_pair(self.reranker.model_name, self.reranker.settings, query, document)

    def load(self) -> None:
        """Read the saved scores once."""
        if self.is_loaded:
            return
        self.is_loaded = True
        for stored in read_json_lines(self.path):
            self.scores_by_key[stored["key"]] = float(stored["score"])
            if "seconds" in stored:
                self.seconds_by_key[stored["key"]] = float(stored["seconds"])

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        """Return a score per document: saved ones as they are, the rest from the reranker."""
        self.load()
        keys = [self.make_key(query, document) for document in documents]
        missing = [
            document
            for document, key in zip(documents, keys, strict=True)
            if key not in self.scores_by_key
        ]
        if missing:
            waited_before = count_reranker_waits(self.reranker)
            started = self.clock()
            new_scores = self.reranker.score(query, missing)
            # Rate-limit waits of a free tier say nothing about the reranker's speed.
            waited = count_reranker_waits(self.reranker) - waited_before
            seconds_per_pair = (self.clock() - started - waited) / len(missing)
            for document, new_score in zip(missing, new_scores, strict=True):
                key = self.make_key(query, document)
                self.scores_by_key[key] = new_score
                self.seconds_by_key[key] = seconds_per_pair
                record = {"key": key, "score": new_score, "seconds": seconds_per_pair}
                append_json_line(self.path, record)
        return [self.scores_by_key[key] for key in keys]

    def find_seconds(self, query: str, documents: Sequence[str]) -> list[float]:
        """Return the saved scoring time of each pair that has one."""
        keys = [self.make_key(query, document) for document in documents]
        return [self.seconds_by_key[key] for key in keys if key in self.seconds_by_key]


def rerank_top(
    ranking: Sequence[int],
    query: str,
    texts: Sequence[str],
    scores: RerankScores,
    depth: int = RERANK_DEPTH,
) -> list[int]:
    """Return the ranking with its first depth candidates reordered by the reranker.

    Equal scores keep the order of the first ranking; the candidates after depth keep their
    places.
    """
    top = list(ranking[:depth])
    top_scores = scores.score(query, [texts[index] for index in top])
    # sorted() is stable, so equal scores keep the first ranking's order.
    reordered = [
        index
        for _score, index in sorted(zip(top_scores, top, strict=True), key=lambda pair: -pair[0])
    ]
    return reordered + list(ranking[depth:])
