"""Embedder that sends texts to the Voyage AI embedding API: the code search model of the paid mode.

voyage-4 found the code of 20 of 20 dev requirements and 9 of 9 held-out ones in the retrieval gate
(ADR-0025). The paid mode is off by default: code sent here leaves the machine for a new third
party, so it is turned on only with the owner's yes and a DPA line.

A Voyage account allows a set number of requests and tokens a minute, so requests are spaced by a
RequestPacer and an HTTP 429 is waited out and tried again. The key is kept as a SecretStr, put
only into the header of each request, and never logged or put in an error message.
"""

import logging
import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import get_args

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from prdrift.application.embedder import (
    EmbeddedTexts,
    Embedder,
    EmbeddingServiceError,
    EmbeddingUsage,
    TextRole,
    check_vectors,
    make_one_line,
    to_unit_rows,
)
from prdrift.domain.code_chunks import count_utf8_bytes

logger = logging.getLogger(__name__)

VOYAGE_API_KEY_VARIABLE = "PRDRIFT_VOYAGE_API_KEY"
VOYAGE_EMBEDDINGS_URL = "https://api.voyageai.com/v1/embeddings"
# Our model names: the prefix says the model runs at Voyage, as "cloudflare:" does for Cloudflare.
VOYAGE_MODEL_PREFIX = "voyage:"
VOYAGE_4_MODEL_NAME = "voyage:voyage-4"
# voyage-4 and voyage-code-4 give 1024 numbers a vector unless asked for another size.
VOYAGE_VECTOR_SIZE = 1024
VOYAGE_BATCH_SIZE = 32
VOYAGE_TIMEOUT_SECONDS = 60.0
# Voyage calls a text a "document" and a question a "query".
VOYAGE_INPUT_TYPES: dict[TextRole, str] = {"query": "query", "passage": "document"}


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
# both limits; a 429 is still waited out. The paid mode assumes a payment method, so this tier.
VOYAGE_TIER_1 = VoyageLimits(seconds_between_requests=60 / 1000, max_tokens_per_request=30_000)
VOYAGE_TIERS = {"free": VOYAGE_FREE_TIER, "tier-1": VOYAGE_TIER_1}
# A rough token estimate for cutting batches: code averages about 3 characters a token. Voyage
# counts with its own tokenizer; a low guess costs only an HTTP 429, which is waited out.
CHARACTERS_PER_TOKEN = 3
VOYAGE_RETRY_LIMIT = 5
VOYAGE_RETRY_WAIT_SECONDS = 60.0
# The longest wait for one 429, whatever Retry-After asks: a run holds its PR's lock while it waits,
# and a minute is the limit window of every Voyage tier.
MAX_RETRY_WAIT_SECONDS = 60.0
# Said in the ledger when an answer had no token count. A token is at least one byte, so the bytes
# are an upper bound and a run never looks cheaper than it was; estimate_tokens() is for batches.
ESTIMATED_TOKENS_NOTE = (
    "estimated for Voyage answers without a token count: one token per UTF-8 byte, an upper bound"
)


def estimate_tokens(text: str) -> int:
    """Return a rough token count of a text, from its length (at least 1)."""
    return max(1, len(text) // CHARACTERS_PER_TOKEN)


def split_by_estimated_tokens(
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


# One pacer per tier for the whole process: both roles, every Voyage model and the experiments'
# reranker share one account's limit.
SHARED_PACERS: dict[VoyageLimits, RequestPacer] = {}


def get_shared_pacer(limits: VoyageLimits) -> RequestPacer:
    """Return the one pacer of the process for these account limits, made on first use."""
    if limits not in SHARED_PACERS:
        SHARED_PACERS[limits] = RequestPacer(limits.seconds_between_requests)
    return SHARED_PACERS[limits]


def read_retry_after(response: httpx.Response) -> float:
    """Return the seconds a 429 answer asks to wait, from 0 to one minute; a minute if it does not say.

    An answer asking for an hour must not stop a run for an hour: after the last try the run fails
    with one line and can be sent again.
    """
    try:
        seconds = float(response.headers["Retry-After"])
    except KeyError, ValueError:
        return VOYAGE_RETRY_WAIT_SECONDS
    if not math.isfinite(seconds):
        return VOYAGE_RETRY_WAIT_SECONDS
    return min(max(seconds, 0.0), MAX_RETRY_WAIT_SECONDS)


def raise_for_error_status(response: httpx.Response, api_model: str) -> None:
    """Raise EmbeddingServiceError with one line for a 4xx or 5xx answer; nothing for a success."""
    if not response.is_error:
        return
    status_code = response.status_code
    if status_code in (401, 403):
        raise EmbeddingServiceError(
            f"Voyage AI refused the key (HTTP {status_code}): check {VOYAGE_API_KEY_VARIABLE}"
        )
    if status_code == 429:
        raise EmbeddingServiceError(
            f"Voyage AI {api_model}: rate limit (HTTP 429) after {VOYAGE_RETRY_LIMIT} tries; "
            "try again later",
            public_reason="a rate limit of the embedding service is reached (HTTP 429)",
        )
    if status_code >= 500:
        raise EmbeddingServiceError(
            f"Voyage AI is busy or down (HTTP {status_code}); try again later",
            public_reason=f"the embedding service is busy or down (HTTP {status_code})",
        )
    # Another 4xx, such as a text that is too long: Voyage's own words say what was wrong. They
    # describe the request, never repeat its texts or the key.
    raise EmbeddingServiceError(
        f"Voyage AI {api_model} refused the request (HTTP {status_code}): "
        f"{make_one_line(response.text) or 'no error details'}"
    )


def post_to_voyage(
    client: httpx.Client,
    url: str,
    api_key: SecretStr,
    payload: dict[str, object],
    pacer: RequestPacer,
    api_model: str,
) -> httpx.Response:
    """Send one request in its turn; wait out an HTTP 429 and try again a few times.

    Any failure is an EmbeddingServiceError with one line that never holds the key.
    """
    headers = {"Authorization": f"Bearer {api_key.get_secret_value()}"}
    for attempt in range(1, VOYAGE_RETRY_LIMIT + 1):
        pacer.wait_turn()
        try:
            response = client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException:
            raise EmbeddingServiceError(
                f"Voyage AI {api_model} did not answer in time; try again later",
                public_reason="the embedding service did not answer in time",
            ) from None
        except httpx.HTTPError as error:
            # The error type only: the request holds the key in its headers.
            raise EmbeddingServiceError(
                f"cannot reach Voyage AI ({type(error).__name__}): check the network"
            ) from None
        if response.status_code != httpx.codes.TOO_MANY_REQUESTS:
            break
        if attempt == VOYAGE_RETRY_LIMIT:
            # The last try failed too: waiting again would only delay the error.
            break
        seconds = read_retry_after(response)
        logger.warning("Voyage %s: rate limited, waiting %.0f s", api_model, seconds)
        pacer.wait(seconds)
    raise_for_error_status(response, api_model)
    return response


class VoyageVector(BaseModel):
    """One row of an answer: the vector and the place of its text in the request."""

    index: int
    embedding: list[float]


class VoyageUsage(BaseModel):
    """What Voyage bills for a request."""

    total_tokens: int | None = None


class VoyageEmbeddingAnswer(BaseModel):
    """The part of an embeddings answer the adapter reads."""

    data: list[VoyageVector]
    usage: VoyageUsage | None = None


class VoyageEmbedder(Embedder):
    """Turns texts into unit vectors with the Voyage AI API, as documents or as queries.

    One embedder embeds texts of one role: Voyage embeds a query (a requirement) differently from
    a document (code), so a search needs one embedder per role.
    """

    provider = "voyage"

    def __init__(
        self,
        api_key: SecretStr,
        model_name: str = VOYAGE_4_MODEL_NAME,
        text_role: TextRole = "passage",
        limits: VoyageLimits = VOYAGE_TIER_1,
        client: httpx.Client | None = None,
        pacer: RequestPacer | None = None,
    ) -> None:
        """Prepare a client; no request is sent yet. Tests pass a client on httpx.MockTransport."""
        if not api_key.get_secret_value():
            raise ValueError(f"Voyage embeddings need {VOYAGE_API_KEY_VARIABLE}")
        if not model_name.startswith(VOYAGE_MODEL_PREFIX):
            raise ValueError(f"a Voyage model name starts with {VOYAGE_MODEL_PREFIX!r}")
        if text_role not in get_args(TextRole):
            raise ValueError(f"text_role must be query or passage, not {text_role!r}")
        self.api_key = api_key
        self.model_name = model_name
        self.api_model = model_name.removeprefix(VOYAGE_MODEL_PREFIX)
        self.text_role = text_role
        self.limits = limits
        self.client = client or httpx.Client(timeout=VOYAGE_TIMEOUT_SECONDS)
        self.pacer = pacer or get_shared_pacer(limits)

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
        """Return the vector size of voyage-4 and voyage-code-4."""
        return VOYAGE_VECTOR_SIZE

    def close(self) -> None:
        """Close the HTTP client."""
        self.client.close()

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one unit vector per text in input order; a blank text gets a zero vector."""
        return self.embed_and_count(texts).vectors

    def embed_and_count(self, texts: Sequence[str]) -> EmbeddedTexts:
        """Return the vectors of embed() with the texts sent and the tokens Voyage counted.

        Each distinct text with meaning is sent once; an error in any batch stops the whole call.
        """
        # dict.fromkeys keeps the first position of every text and drops repeats.
        texts_with_meaning = [text for text in dict.fromkeys(texts) if text.strip()]
        vector_by_text: dict[str, list[float]] = {}
        input_tokens = 0
        is_estimated = False
        batches = split_by_estimated_tokens(
            texts_with_meaning, VOYAGE_BATCH_SIZE, self.limits.max_tokens_per_request
        )
        for number, batch in enumerate(batches, start=1):
            logger.debug("Voyage %s: batch %d of %d", self.api_model, number, len(batches))
            batch_vectors, batch_tokens = self.embed_batch(batch)
            vector_by_text.update(zip(batch, batch_vectors, strict=True))
            if batch_tokens is None:
                input_tokens += sum(count_utf8_bytes(text) for text in batch)
                is_estimated = True
            else:
                input_tokens += batch_tokens

        vectors = []
        for text in texts:
            if text in vector_by_text:
                # A copy: a caller that changes one vector must not change its duplicates.
                vectors.append(list(vector_by_text[text]))
            else:
                vectors.append([0.0] * self.vector_size)
        if is_estimated:
            token_count_note = ESTIMATED_TOKENS_NOTE
        else:
            token_count_note = None
        usage = EmbeddingUsage(
            text_count=len(texts_with_meaning),
            input_tokens=input_tokens,
            token_count_note=token_count_note,
        )
        return EmbeddedTexts(vectors=vectors, usage=usage)

    def embed_batch(self, batch: list[str]) -> tuple[list[list[float]], int | None]:
        """Return the unit vectors of one batch in input order, and its tokens if counted."""
        payload: dict[str, object] = {
            "input": batch,
            "model": self.api_model,
            "input_type": VOYAGE_INPUT_TYPES[self.text_role],
            # A text longer than the model reads is an error, never cut without a word
            # (ADR-0023 point 5). Code chunks are far below voyage-4's 32,000 tokens.
            "truncation": False,
        }
        response = post_to_voyage(
            self.client, VOYAGE_EMBEDDINGS_URL, self.api_key, payload, self.pacer, self.api_model
        )
        try:
            answer = VoyageEmbeddingAnswer.model_validate(response.json())
        except ValueError, ValidationError:
            # ValueError: not JSON at all, such as an HTML page from a proxy.
            raise EmbeddingServiceError(
                f"Voyage AI {self.api_model} sent an answer without a list of vectors"
            ) from None
        # The API may return rows in any order; the index says which text each one is.
        rows = sorted(answer.data, key=lambda row: row.index)
        if [row.index for row in rows] != list(range(len(batch))):
            raise EmbeddingServiceError(
                f"Voyage AI {self.api_model}: {len(rows)} vectors for {len(batch)} texts"
            )
        vectors = [row.embedding for row in rows]
        check_vectors(vectors, len(batch), self.vector_size, self.model_name)
        if answer.usage is None:
            batch_tokens = None
        else:
            batch_tokens = answer.usage.total_tokens
        return to_unit_rows(vectors).tolist(), batch_tokens
