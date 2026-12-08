"""Embedder that sends texts to BAAI/bge-m3 on Cloudflare Workers AI (ADR-0023).

The same model as the local default (ADR-0022), run by Cloudflare: the server needs neither
PyTorch nor 3-4 GB of memory for it. Its vectors get their own model name and revision, because
Cloudflare runs its own copy of the weights on its own hardware, so they are never compared with
vectors of the local model.

The API token lives only in the HTTP client's headers: it is never stored on the object in plain
text, logged or put in an error message.
"""

import logging
import re
from collections.abc import Sequence
from typing import Self

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from prdrift.application.embedder import (
    EmbeddedTexts,
    Embedder,
    EmbeddingServiceError,
    EmbeddingUsage,
    check_vectors,
    to_unit_rows,
)

logger = logging.getLogger(__name__)

CLOUDFLARE_MODEL_ID = "@cf/baai/bge-m3"
# The provider is part of the name, so a stored vector of the local "BAAI/bge-m3" never matches.
CLOUDFLARE_MODEL_NAME = f"cloudflare:{CLOUDFLARE_MODEL_ID}"
# Cloudflare does not publish which commit of the weights it runs. The label changes by hand when
# Cloudflare announces a new version of the model; every stored vector is then embedded again.
CLOUDFLARE_MODEL_REVISION = "cloudflare-2026-12"
BGE_M3_VECTOR_SIZE = 1024

API_URL_TEMPLATE = "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model_id}"
# A Cloudflare account id is 32 hex characters. It goes into the URL path, so anything else (a
# slash, a question mark) is refused before a request is built from it.
ACCOUNT_ID_PATTERN = re.compile(r"[0-9a-f]{32}")
# The text form of the request takes at most 100 texts (Cloudflare docs, 2026-12-06).
MAX_TEXTS_PER_REQUEST = 100
# The 60,000-token context window counts the whole request, not each text: 100 code chunks of about
# 4000 characters (105,281 tokens) were refused with HTTP 413 on 2026-12-06. One character is at
# most about one bge-m3 token, so 50,000 characters always fit, with room left for the output
# tokens Cloudflare counts in too.
MAX_CHARACTERS_PER_REQUEST = 50_000
# Cloudflare's error code for "the daily free allowance of 10,000 neurons is used up".
DAILY_ALLOWANCE_ERROR_CODE = 3036
DEFAULT_TIMEOUT_SECONDS = 60.0
CONNECT_TIMEOUT_SECONDS = 10.0
# Cloudflare's own error text is shown up to this length, on one line.
MAX_ERROR_TEXT_CHARACTERS = 200
# The name Cloudflare gives the first cost metric of a bge-m3 answer (seen on 2026-12-06).
INPUT_TOKENS_METRIC_NAME = "input_tokens"
# Said in the ledger when an answer had no token count and the characters were counted instead.
ESTIMATED_TOKENS_NOTE = (
    "estimated for requests without a token count from Cloudflare: one token per character, "
    "an upper bound for bge-m3"
)


class CloudflareUsageMeta(BaseModel):
    """The "meta" part of an answer: what Cloudflare bills for the request."""

    cost_metric_name_1: str | None = None
    cost_metric_value_1: float | None = None


class CloudflareEmbeddingResult(BaseModel):
    """The part of the answer the adapter reads: one vector per text, in request order."""

    data: list[list[float]]
    meta: CloudflareUsageMeta | None = None

    def read_input_tokens(self) -> int | None:
        """Return the input tokens Cloudflare counted, or None when the answer does not say."""
        if self.meta is None or self.meta.cost_metric_name_1 != INPUT_TOKENS_METRIC_NAME:
            return None
        if self.meta.cost_metric_value_1 is None:
            return None
        return round(self.meta.cost_metric_value_1)


class CloudflareEmbeddingAnswer(BaseModel):
    """The JSON envelope every Workers AI answer comes in."""

    result: CloudflareEmbeddingResult


class CloudflareError(BaseModel):
    """One item of the "errors" list of a failed answer."""

    code: int | None = None
    message: str = ""


class CloudflareErrorAnswer(BaseModel):
    """The envelope of a failed answer."""

    errors: list[CloudflareError] = []


def read_errors(response: httpx.Response) -> list[CloudflareError]:
    """Return the errors Cloudflare listed in a failed answer, or none when it is not JSON."""
    try:
        return CloudflareErrorAnswer.model_validate(response.json()).errors
    except ValueError, ValidationError:
        return []


def make_one_line(text: str) -> str:
    """Return the text on one line, cut to MAX_ERROR_TEXT_CHARACTERS."""
    one_line = " ".join(text.split())
    if len(one_line) > MAX_ERROR_TEXT_CHARACTERS:
        return one_line[:MAX_ERROR_TEXT_CHARACTERS] + "..."
    return one_line


def split_into_batches(texts: list[str]) -> list[list[str]]:
    """Return the texts in order, in batches within MAX_TEXTS_PER_REQUEST and the character limit.

    A single text over MAX_CHARACTERS_PER_REQUEST gets a batch of its own; Cloudflare then refuses
    it with a clear error. The code chunker keeps chunks far below that size, so it is a bug.
    """
    batches: list[list[str]] = []
    batch: list[str] = []
    batch_characters = 0
    for text in texts:
        is_full = len(batch) == MAX_TEXTS_PER_REQUEST
        is_too_long = batch_characters + len(text) > MAX_CHARACTERS_PER_REQUEST
        if batch and (is_full or is_too_long):
            batches.append(batch)
            batch = []
            batch_characters = 0
        batch.append(text)
        batch_characters += len(text)
    if batch:
        batches.append(batch)
    return batches


def make_sendable(text: str) -> str:
    """Return the text with every lone surrogate replaced by "?", so it can be sent as UTF-8.

    A lone surrogate is what a byte that is not UTF-8 becomes when text is decoded with
    errors="surrogateescape"; JSON cannot carry it, and httpx would fail with a UnicodeEncodeError.
    """
    return text.encode("utf-8", errors="replace").decode("utf-8")


def raise_for_error_status(response: httpx.Response) -> None:
    """Raise EmbeddingServiceError with one line for a 4xx or 5xx answer; nothing for a success."""
    if not response.is_error:
        return
    status_code = response.status_code
    errors = read_errors(response)
    if status_code in (401, 403):
        raise EmbeddingServiceError(
            f"Cloudflare Workers AI refused the token (HTTP {status_code}): check "
            "PRDRIFT_CLOUDFLARE_API_TOKEN, its Workers AI permission and "
            "PRDRIFT_CLOUDFLARE_ACCOUNT_ID"
        )
    if any(error.code == DAILY_ALLOWANCE_ERROR_CODE for error in errors):
        raise EmbeddingServiceError(
            "Cloudflare Workers AI: the daily free allowance of 10,000 neurons is used up "
            f"(code {DAILY_ALLOWANCE_ERROR_CODE}); it is renewed at 00:00 UTC"
        )
    if status_code == 429 or status_code >= 500:
        raise EmbeddingServiceError(
            f"Cloudflare Workers AI is busy or down (HTTP {status_code}); try again later"
        )
    # Another 4xx, such as a text that is too long: Cloudflare's own words say what was wrong.
    # They describe the request, never repeat its texts or the token.
    if errors:
        details = make_one_line(errors[0].message)
    else:
        details = "no error details"
    raise EmbeddingServiceError(
        f"Cloudflare Workers AI refused the request (HTTP {status_code}): {details}"
    )


class CloudflareEmbedder(Embedder):
    """Turns texts into unit vectors with bge-m3 on Cloudflare Workers AI."""

    provider = "cloudflare"
    model_name = CLOUDFLARE_MODEL_NAME

    def __init__(
        self,
        api_token: SecretStr,
        account_id: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Prepare a client; no request is sent yet. Tests pass an httpx.MockTransport."""
        if not api_token.get_secret_value() or not account_id:
            raise ValueError(
                "Cloudflare embeddings need PRDRIFT_CLOUDFLARE_API_TOKEN and "
                "PRDRIFT_CLOUDFLARE_ACCOUNT_ID"
            )
        if not ACCOUNT_ID_PATTERN.fullmatch(account_id):
            raise ValueError("PRDRIFT_CLOUDFLARE_ACCOUNT_ID must be 32 characters 0-9 and a-f")
        self.timeout_seconds = timeout_seconds
        self.url = API_URL_TEMPLATE.format(account_id=account_id, model_id=CLOUDFLARE_MODEL_ID)
        timeout = httpx.Timeout(
            timeout_seconds, connect=min(CONNECT_TIMEOUT_SECONDS, timeout_seconds)
        )
        self.http_client = httpx.Client(
            headers={
                "Authorization": f"Bearer {api_token.get_secret_value()}",
                "User-Agent": "prdrift",
            },
            timeout=timeout,
            transport=transport,
        )

    def close(self) -> None:
        """Close the connections of the HTTP client."""
        self.http_client.close()

    def __enter__(self) -> Self:
        """Let the embedder be used in a with-block, which closes it at the end."""
        return self

    def __exit__(self, *exception_info: object) -> None:
        """Close the client when the with-block ends, also after an error."""
        self.close()

    @property
    def model_revision(self) -> str:
        """Return the fixed label of Cloudflare's copy of the weights."""
        return CLOUDFLARE_MODEL_REVISION

    @property
    def vector_size(self) -> int:
        """Return the vector size of bge-m3."""
        return BGE_M3_VECTOR_SIZE

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one unit vector per text in input order; a blank text gets a zero vector.

        Each distinct text is sent once, in requests of at most MAX_TEXTS_PER_REQUEST texts and
        MAX_CHARACTERS_PER_REQUEST characters.
        """
        return self.embed_and_count(texts).vectors

    def embed_and_count(self, texts: Sequence[str]) -> EmbeddedTexts:
        """Return the vectors of embed() with the texts sent and the input tokens Cloudflare counted.

        A request whose answer has no token count is counted as one token per character, and the
        usage says so: an upper bound never makes a run look cheaper than it was.
        """
        # dict.fromkeys keeps the first position of every text and drops repeats.
        unique_texts = list(dict.fromkeys(texts))
        # Cloudflare refuses an empty text, and a blank one means nothing, so neither is sent.
        texts_with_meaning = [text for text in unique_texts if text.strip()]
        vector_by_text: dict[str, list[float]] = {}
        input_tokens = 0
        is_estimated = False
        for batch in split_into_batches(texts_with_meaning):
            batch_vectors, batch_tokens = self.embed_batch(batch)
            vector_by_text.update(zip(batch, batch_vectors, strict=True))
            if batch_tokens is None:
                input_tokens += sum(len(text) for text in batch)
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

    def embed_batch(self, texts: list[str]) -> tuple[list[list[float]], int | None]:
        """Return the unit vectors of one batch in one request, and its input tokens if counted."""
        logger.debug("Cloudflare embeddings: %d texts", len(texts))
        sendable_texts = [make_sendable(text) for text in texts]
        try:
            # truncate_inputs false: a text longer than the model reads is an error, never cut
            # without a word (ADR-0023 point 5).
            response = self.http_client.post(
                self.url, json={"text": sendable_texts, "truncate_inputs": False}
            )
        except httpx.TimeoutException:
            raise EmbeddingServiceError(
                f"Cloudflare Workers AI did not answer in {self.timeout_seconds:g} s; "
                "try again later"
            ) from None
        except httpx.HTTPError as error:
            # The error type only: the request holds the token in its headers.
            raise EmbeddingServiceError(
                f"cannot reach Cloudflare Workers AI ({type(error).__name__}): check the network"
            ) from None
        raise_for_error_status(response)
        try:
            answer = CloudflareEmbeddingAnswer.model_validate(response.json())
        except ValueError, ValidationError:
            # ValueError: not JSON at all, such as an HTML page from a proxy.
            raise EmbeddingServiceError(
                "Cloudflare Workers AI sent an answer without a list of vectors"
            ) from None
        check_vectors(answer.result.data, len(texts), self.vector_size, self.model_name)
        # Cloudflare's vectors are close to length 1 but not exactly (0.9998 was seen); scaling
        # them makes a cosine equal to a dot product, as for the local model.
        return to_unit_rows(answer.result.data).tolist(), answer.result.read_input_tokens()
