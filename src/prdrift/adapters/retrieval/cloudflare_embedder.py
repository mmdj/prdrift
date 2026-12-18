"""Embedder that sends texts to an embedding model on Cloudflare Workers AI (ADR-0023).

Two models: BAAI/bge-m3, the local default (ADR-0022), and Qwen3-Embedding-0.6B, the code search
model of the free mode (ADR-0025). Run by Cloudflare, the server needs neither PyTorch nor 3-4 GB of
memory for them. Their vectors get their own model name and revision, because Cloudflare runs its
own copy of the weights on its own hardware, so they are never compared with vectors of a local
model.

The API token lives only in the HTTP client's headers: it is never stored on the object in plain
text, logged or put in an error message.
"""

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Self, get_args

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from prdrift.application.embedder import (
    EmbeddedTexts,
    Embedder,
    EmbeddingServiceError,
    EmbeddingUsage,
    TextRole,
    check_vectors,
    to_unit_rows,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CloudflareModel:
    """One embedding model on Workers AI and the shape of the request it takes."""

    model_id: str
    vector_size: int
    max_texts_per_request: int
    # The task line Qwen3 reads before every query; None for a model with one "text" field for
    # both roles (bge-m3). A model with an instruction takes queries and documents apart.
    query_instruction: str | None
    # The longest text in UTF-8 bytes that is sent, for a model that cannot be told to refuse a
    # text it would cut; None when Cloudflare refuses a long text itself (truncate_inputs false).
    max_text_bytes: int | None = None

    @property
    def model_name(self) -> str:
        """Return the stored model name; the provider in it keeps local vectors from matching."""
        return f"cloudflare:{self.model_id}"


# The text form of the bge-m3 request takes at most 100 texts (Cloudflare docs, 2026-12-06).
MAX_TEXTS_PER_REQUEST = 100
BGE_M3_VECTOR_SIZE = 1024
BGE_M3_ON_CLOUDFLARE = CloudflareModel(
    model_id="@cf/baai/bge-m3",
    vector_size=BGE_M3_VECTOR_SIZE,
    max_texts_per_request=MAX_TEXTS_PER_REQUEST,
    query_instruction=None,
)
# The task line the retrieval gate measured with the local Qwen3 (ADR-0025, decision 6). Cloudflare's
# default line is for web search, so this one is always sent with the queries.
QWEN3_QUERY_INSTRUCTION = (
    "Given a software requirement, retrieve the source code that implements it"
)
# Queries and documents are separate fields of at most 32 texts each; the model reads 8,192 tokens
# per text and has no truncate option (Cloudflare docs, 2026-12-18), so a longer text might be cut
# without a word. Its tokenizer works on bytes and a token is at least one byte, so a text of at
# most 8,192 UTF-8 bytes always fits; a longer one is refused before it is sent (ADR-0023 point 5).
QWEN3_MAX_TEXTS_PER_REQUEST = 32
QWEN3_MAX_TEXT_BYTES = 8_192
QWEN3_ON_CLOUDFLARE = CloudflareModel(
    model_id="@cf/qwen/qwen3-embedding-0.6b",
    vector_size=1024,
    max_texts_per_request=QWEN3_MAX_TEXTS_PER_REQUEST,
    query_instruction=QWEN3_QUERY_INSTRUCTION,
    max_text_bytes=QWEN3_MAX_TEXT_BYTES,
)
CLOUDFLARE_MODEL_NAME = BGE_M3_ON_CLOUDFLARE.model_name
QWEN3_CLOUDFLARE_MODEL_NAME = QWEN3_ON_CLOUDFLARE.model_name
# Cloudflare does not publish which commit of the weights it runs. The label changes by hand when
# Cloudflare announces a new version of the model; every stored vector is then embedded again.
CLOUDFLARE_MODEL_REVISION = "cloudflare-2026-12"

API_URL_TEMPLATE = "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model_id}"
# A Cloudflare account id is 32 hex characters. It goes into the URL path, so anything else (a
# slash, a question mark) is refused before a request is built from it.
ACCOUNT_ID_PATTERN = re.compile(r"[0-9a-f]{32}")
# The 60,000-token context window counts the whole request, not each text: 100 code chunks of about
# 4000 characters (105,281 tokens) were refused with HTTP 413 on 2026-12-06. One character is at
# most about one bge-m3 token, so 50,000 characters always fit, with room left for the output
# tokens Cloudflare counts in too. Qwen3 gets the same limit: its docs give no limit per request.
MAX_CHARACTERS_PER_REQUEST = 50_000
# Cloudflare's error codes for "the daily free allowance of 10,000 neurons is used up": 3036 (seen
# 2026-12-06) and 4006 ("you have used up your daily free allocation", seen 2026-12-18).
DAILY_ALLOWANCE_ERROR_CODES = (3036, 4006)
DEFAULT_TIMEOUT_SECONDS = 60.0
CONNECT_TIMEOUT_SECONDS = 10.0
# Cloudflare's own error text is shown up to this length, on one line.
MAX_ERROR_TEXT_CHARACTERS = 200
# The name Cloudflare gives the first cost metric of a bge-m3 answer (seen on 2026-12-06).
INPUT_TOKENS_METRIC_NAME = "input_tokens"
# Said in the ledger when an answer had no token count and the UTF-8 bytes were counted instead.
ESTIMATED_TOKENS_NOTE = (
    "estimated for requests without a token count from Cloudflare: one token per UTF-8 byte, "
    "an upper bound for both models"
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


def count_utf8_bytes(text: str) -> int:
    """Return the size of a text in UTF-8 bytes, as it is sent (a lone surrogate counts as "?")."""
    return len(make_sendable(text).encode("utf-8"))


def make_one_line(text: str) -> str:
    """Return the text on one line, cut to MAX_ERROR_TEXT_CHARACTERS."""
    one_line = " ".join(text.split())
    if len(one_line) > MAX_ERROR_TEXT_CHARACTERS:
        return one_line[:MAX_ERROR_TEXT_CHARACTERS] + "..."
    return one_line


def split_into_batches(texts: list[str], max_texts: int = MAX_TEXTS_PER_REQUEST) -> list[list[str]]:
    """Return the texts in order, in batches of at most max_texts and the character limit.

    A single text over MAX_CHARACTERS_PER_REQUEST gets a batch of its own; Cloudflare then refuses
    it with a clear error. The code chunker keeps chunks far below that size, so it is a bug.
    """
    batches: list[list[str]] = []
    batch: list[str] = []
    batch_characters = 0
    for text in texts:
        is_full = len(batch) == max_texts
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
    allowance_codes = [error.code for error in errors if error.code in DAILY_ALLOWANCE_ERROR_CODES]
    if allowance_codes:
        raise EmbeddingServiceError(
            "Cloudflare Workers AI: the daily free allowance of 10,000 neurons is used up "
            f"(code {allowance_codes[0]}); it is renewed at 00:00 UTC"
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
    """Turns texts into unit vectors with an embedding model on Cloudflare Workers AI.

    One embedder embeds texts of one role: Qwen3 embeds a query (a requirement) differently from a
    document (code), so a search needs one embedder per role. bge-m3 ignores the role.
    """

    provider = "cloudflare"

    def __init__(
        self,
        api_token: SecretStr,
        account_id: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.BaseTransport | None = None,
        model: CloudflareModel = BGE_M3_ON_CLOUDFLARE,
        text_role: TextRole = "passage",
    ) -> None:
        """Prepare a client; no request is sent yet. Tests pass an httpx.MockTransport."""
        if text_role not in get_args(TextRole):
            raise ValueError(f"text_role must be query or passage, not {text_role!r}")
        if not api_token.get_secret_value() or not account_id:
            raise ValueError(
                "Cloudflare embeddings need PRDRIFT_CLOUDFLARE_API_TOKEN and "
                "PRDRIFT_CLOUDFLARE_ACCOUNT_ID"
            )
        if not ACCOUNT_ID_PATTERN.fullmatch(account_id):
            raise ValueError("PRDRIFT_CLOUDFLARE_ACCOUNT_ID must be 32 characters 0-9 and a-f")
        self.model = model
        self.model_name = model.model_name
        self.text_role = text_role
        self.timeout_seconds = timeout_seconds
        self.url = API_URL_TEMPLATE.format(account_id=account_id, model_id=model.model_id)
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
        """Return the vector size of the model."""
        return self.model.vector_size

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one unit vector per text in input order; a blank text gets a zero vector.

        Each distinct text is sent once, in requests within the model's text limit and
        MAX_CHARACTERS_PER_REQUEST characters.
        """
        return self.embed_and_count(texts).vectors

    def embed_and_count(self, texts: Sequence[str]) -> EmbeddedTexts:
        """Return the vectors of embed() with the texts sent and the input tokens Cloudflare counted.

        A request whose answer has no token count is counted as one token per UTF-8 byte, and the
        usage says so: an upper bound never makes a run look cheaper than it was. A token of either
        model is at least one byte, while a Hebrew letter is two bytes and may be two Qwen3 tokens.
        """
        # dict.fromkeys keeps the first position of every text and drops repeats.
        unique_texts = list(dict.fromkeys(texts))
        # Cloudflare refuses an empty text, and a blank one means nothing, so neither is sent.
        texts_with_meaning = [text for text in unique_texts if text.strip()]
        self.refuse_texts_too_long(texts_with_meaning)
        vector_by_text: dict[str, list[float]] = {}
        input_tokens = 0
        is_estimated = False
        for batch in split_into_batches(texts_with_meaning, self.model.max_texts_per_request):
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

    def refuse_texts_too_long(self, texts: Sequence[str]) -> None:
        """Raise EmbeddingServiceError before any request when a text is longer than the model reads.

        The message gives the size only, never the text: it may be a customer's code.
        """
        max_text_bytes = self.model.max_text_bytes
        if max_text_bytes is None:
            return
        longest_bytes = max((count_utf8_bytes(text) for text in texts), default=0)
        if longest_bytes > max_text_bytes:
            raise EmbeddingServiceError(
                f"{self.model.model_id} reads at most {max_text_bytes:,} bytes per text and "
                f"would cut a text of {longest_bytes:,} bytes without a word; nothing was sent"
            )

    def make_request_body(self, texts: list[str]) -> dict[str, object]:
        """Return the JSON body of one request: one "text" field, or the field of the text role."""
        if self.model.query_instruction is None:
            # truncate_inputs false: a text longer than the model reads is an error, never cut
            # without a word (ADR-0023 point 5).
            return {"text": texts, "truncate_inputs": False}
        if self.text_role == "query":
            return {"queries": texts, "instruction": self.model.query_instruction}
        # Documents get no instruction: Qwen3 puts the task line before queries only.
        return {"documents": texts}

    def embed_batch(self, texts: list[str]) -> tuple[list[list[float]], int | None]:
        """Return the unit vectors of one batch in one request, and its input tokens if counted."""
        logger.debug("Cloudflare embeddings, %s: %d texts", self.model.model_id, len(texts))
        sendable_texts = [make_sendable(text) for text in texts]
        try:
            response = self.http_client.post(self.url, json=self.make_request_body(sendable_texts))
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
