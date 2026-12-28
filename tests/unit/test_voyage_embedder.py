"""Tests for the Voyage AI embedder of the paid code search mode, with a fake API and no network."""

import json
import math

import httpx
import pytest
from pydantic import SecretStr

from prdrift.adapters.retrieval.voyage_embedder import (
    ESTIMATED_TOKENS_NOTE,
    VOYAGE_BATCH_SIZE,
    VOYAGE_FREE_TIER,
    VOYAGE_TIER_1,
    VOYAGE_VECTOR_SIZE,
    RequestPacer,
    VoyageEmbedder,
    get_shared_pacer,
    split_by_estimated_tokens,
)
from prdrift.application.embedder import EmbeddingServiceError

API_KEY = "secret-key-not-real"


class FakeClock:
    """A clock and a sleep for RequestPacer: sleeping moves the clock, no real time passes."""

    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def read(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_pacer(seconds_between_requests: float = 0.0) -> tuple[RequestPacer, FakeClock]:
    """Return a pacer on a fake clock, so tests never really wait."""
    clock = FakeClock()
    return RequestPacer(seconds_between_requests, clock=clock.read, sleep=clock.sleep), clock


def make_vector(seed: int, length: float = 2.0) -> list[float]:
    """Return a vector of VOYAGE_VECTOR_SIZE numbers that points one way per seed, not unit length."""
    vector = [0.0] * VOYAGE_VECTOR_SIZE
    vector[seed % VOYAGE_VECTOR_SIZE] = length
    return vector


def make_voyage_client(
    requests: list[dict[str, object]],
    status_code: int = 200,
    drop_one: bool = False,
    rate_limited_answers: int = 0,
    retry_after: str | None = None,
    error_text: str = "invalid api key",
    total_tokens: int | None = 7,
) -> httpx.Client:
    """Return an HTTP client whose fake Voyage API answers with index-shuffled vectors.

    The vector of a text points along the text's length. The first rate_limited_answers requests
    get HTTP 429, with retry_after in its header.
    """

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append({"body": body, "authorization": request.headers["Authorization"]})
        if len(requests) <= rate_limited_answers:
            headers = {} if retry_after is None else {"Retry-After": retry_after}
            return httpx.Response(429, headers=headers, text="rate limit")
        if status_code != 200:
            return httpx.Response(status_code, text=error_text)
        rows = [
            {"index": index, "embedding": make_vector(len(text))}
            for index, text in enumerate(body["input"])
        ]
        if drop_one:
            rows = rows[1:]
        answer_json: dict[str, object] = {"data": list(reversed(rows))}
        if total_tokens is not None:
            answer_json["usage"] = {"total_tokens": total_tokens}
        # The API may return rows in any order; the index says which text each one is.
        return httpx.Response(200, json=answer_json)

    return httpx.Client(transport=httpx.MockTransport(answer))


def make_voyage_embedder(
    client: httpx.Client,
    pacer: RequestPacer | None = None,
    model_name: str = "voyage:voyage-4",
    text_role: str = "passage",
) -> VoyageEmbedder:
    """Return a Voyage embedder on a fake API and a pacer that never waits."""
    return VoyageEmbedder(
        SecretStr(API_KEY),
        model_name,
        text_role=text_role,  # type: ignore[arg-type]
        client=client,
        pacer=pacer or make_pacer()[0],
    )


@pytest.mark.parametrize(("text_role", "input_type"), [("passage", "document"), ("query", "query")])
def test_voyage_sends_model_role_and_no_truncation_and_keeps_input_order(
    text_role: str, input_type: str
) -> None:
    requests: list[dict[str, object]] = []
    embedder = make_voyage_embedder(
        make_voyage_client(requests), model_name="voyage:voyage-code-4", text_role=text_role
    )

    vectors = embedder.embed(["a", "bb", "ccc"])

    # Unit vectors, in input order although the fake API answers in reverse.
    assert [vector.index(1.0) for vector in vectors] == [1, 2, 3]
    assert requests[0]["body"] == {
        "input": ["a", "bb", "ccc"],
        "model": "voyage-code-4",
        "input_type": input_type,
        "truncation": False,
    }
    assert requests[0]["authorization"] == f"Bearer {API_KEY}"
    assert embedder.model_name == "voyage:voyage-code-4"
    assert embedder.model_revision == "voyage-code-4"
    assert embedder.vector_size == VOYAGE_VECTOR_SIZE
    assert embedder.max_text_bytes is None


def test_voyage_vectors_have_length_one() -> None:
    vector = make_voyage_embedder(make_voyage_client([])).embed(["text"])[0]

    assert math.isclose(math.sqrt(sum(value * value for value in vector)), 1.0)


def test_voyage_sends_each_text_once_and_no_blank_text() -> None:
    requests: list[dict[str, object]] = []
    embedder = make_voyage_embedder(make_voyage_client(requests))

    vectors = embedder.embed(["a = 1", "", "a = 1", "   "])

    assert requests[0]["body"]["input"] == ["a = 1"]  # type: ignore[index]
    assert vectors[0] == vectors[2]
    assert vectors[1] == [0.0] * VOYAGE_VECTOR_SIZE
    assert vectors[3] == [0.0] * VOYAGE_VECTOR_SIZE
    # A copy per position: changing one vector does not change its duplicate.
    vectors[0][0] = 5.0
    assert vectors[2][0] == 0.0


def test_voyage_empty_list_sends_nothing() -> None:
    requests: list[dict[str, object]] = []

    assert make_voyage_embedder(make_voyage_client(requests)).embed([]) == []
    assert requests == []


def test_voyage_sends_long_lists_in_batches() -> None:
    requests: list[dict[str, object]] = []
    embedder = make_voyage_embedder(make_voyage_client(requests))

    vectors = embedder.embed([f"text {index}" for index in range(VOYAGE_BATCH_SIZE + 1)])

    assert len(vectors) == VOYAGE_BATCH_SIZE + 1
    assert [len(request["body"]["input"]) for request in requests] == [VOYAGE_BATCH_SIZE, 1]  # type: ignore[index]


def test_voyage_usage_sums_the_tokens_voyage_counted() -> None:
    embedder = make_voyage_embedder(make_voyage_client([], total_tokens=7))

    embedded = embedder.embed_and_count([f"text {index}" for index in range(VOYAGE_BATCH_SIZE + 1)])

    assert embedded.usage.text_count == VOYAGE_BATCH_SIZE + 1
    assert embedded.usage.input_tokens == 14
    assert embedded.usage.token_count_note is None


def test_voyage_usage_is_estimated_and_says_so_when_voyage_does_not_count() -> None:
    embedder = make_voyage_embedder(make_voyage_client([], total_tokens=None))

    # Two Hebrew letters and a space: 5 UTF-8 bytes, an upper bound of the tokens.
    embedded = embedder.embed_and_count(["\u05d0\u05d1 "])

    assert embedded.usage.input_tokens == 5
    assert embedded.usage.token_count_note == ESTIMATED_TOKENS_NOTE


@pytest.mark.parametrize(
    ("status_code", "message"),
    [
        (401, "refused the key \\(HTTP 401\\): check PRDRIFT_VOYAGE_API_KEY"),
        (403, "refused the key \\(HTTP 403\\)"),
        (500, "busy or down \\(HTTP 500\\)"),
        (400, "refused the request \\(HTTP 400\\): invalid api key"),
    ],
)
def test_voyage_http_error_is_one_line_without_the_key(status_code: int, message: str) -> None:
    embedder = make_voyage_embedder(make_voyage_client([], status_code=status_code))

    with pytest.raises(EmbeddingServiceError, match=message) as error:
        embedder.embed(["a"])

    assert API_KEY not in str(error.value)
    assert "\n" not in str(error.value)


def test_voyage_own_error_text_is_not_in_the_public_reason() -> None:
    client = make_voyage_client([], status_code=400, error_text="bad request of org_01madeup")

    with pytest.raises(EmbeddingServiceError, match="org_01madeup") as error:
        make_voyage_embedder(client).embed(["a"])

    assert error.value.public_reason == "the embedding service gave no usable answer"


def test_voyage_long_error_text_is_cut_to_one_short_line() -> None:
    client = make_voyage_client([], status_code=400, error_text="bad\n" + "x" * 500)

    with pytest.raises(EmbeddingServiceError) as error:
        make_voyage_embedder(client).embed(["a"])

    assert "\n" not in str(error.value)
    assert len(str(error.value)) < 300


def test_voyage_timeout_is_one_line() -> None:
    def time_out(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    client = httpx.Client(transport=httpx.MockTransport(time_out))

    with pytest.raises(EmbeddingServiceError, match="did not answer in time"):
        make_voyage_embedder(client).embed(["a"])


def test_voyage_network_error_names_only_its_type() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot connect with Bearer {API_KEY}", request=request)

    client = httpx.Client(transport=httpx.MockTransport(fail))

    with pytest.raises(EmbeddingServiceError, match="ConnectError") as error:
        make_voyage_embedder(client).embed(["a"])

    assert API_KEY not in str(error.value)


def test_voyage_answer_with_a_missing_vector_is_an_error() -> None:
    embedder = make_voyage_embedder(make_voyage_client([], drop_one=True))

    with pytest.raises(EmbeddingServiceError, match="1 vectors for 2 texts"):
        embedder.embed(["a", "b"])


def test_voyage_answer_that_is_not_json_is_an_error() -> None:
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, text="<html>"))
    )

    with pytest.raises(EmbeddingServiceError, match="without a list of vectors"):
        make_voyage_embedder(client).embed(["a"])


def test_voyage_waits_out_a_rate_limit_and_retries() -> None:
    requests: list[dict[str, object]] = []
    pacer, clock = make_pacer()
    client = make_voyage_client(requests, rate_limited_answers=2, retry_after="7")

    vectors = make_voyage_embedder(client, pacer).embed(["a"])

    assert len(vectors) == 1
    assert len(requests) == 3
    assert clock.sleeps == [7.0, 7.0]


def test_voyage_rate_limit_without_retry_after_waits_a_minute() -> None:
    pacer, clock = make_pacer()
    client = make_voyage_client([], rate_limited_answers=1)

    make_voyage_embedder(client, pacer).embed(["a"])

    assert clock.sleeps == [60.0]


@pytest.mark.parametrize(
    ("retry_after", "expected_wait"),
    [("3600", 60.0), ("-5", 0.0), ("inf", 60.0), ("nan", 60.0), ("soon", 60.0)],
)
def test_voyage_never_waits_more_than_a_minute_for_one_rate_limit(
    retry_after: str, expected_wait: float
) -> None:
    pacer, clock = make_pacer()
    client = make_voyage_client([], rate_limited_answers=1, retry_after=retry_after)

    make_voyage_embedder(client, pacer).embed(["a"])

    assert clock.sleeps == [expected_wait]


def test_voyage_gives_up_after_the_retry_limit_with_one_line() -> None:
    requests: list[dict[str, object]] = []
    client = make_voyage_client(requests, rate_limited_answers=100)
    pacer, clock = make_pacer()

    with pytest.raises(
        EmbeddingServiceError, match="rate limit \\(HTTP 429\\) after 5 tries"
    ) as error:
        make_voyage_embedder(client, pacer).embed(["a"])

    assert error.value.public_reason == (
        "a rate limit of the embedding service is reached (HTTP 429)"
    )
    assert len(requests) == 5
    # No wait after the last try: it would only delay the error.
    assert clock.sleeps == [60.0] * 4


@pytest.mark.parametrize(
    ("api_key", "model_name", "text_role", "message"),
    [
        ("", "voyage:voyage-4", "query", "PRDRIFT_VOYAGE_API_KEY"),
        (API_KEY, "voyage-4", "query", "starts with"),
        (API_KEY, "voyage:voyage-4", "document", "text_role"),
    ],
)
def test_voyage_refuses_no_key_a_bad_model_name_or_role(
    api_key: str, model_name: str, text_role: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        VoyageEmbedder(SecretStr(api_key), model_name, text_role)  # type: ignore[arg-type]


def test_the_key_is_not_in_the_embedder_text() -> None:
    embedder = make_voyage_embedder(make_voyage_client([]))

    assert API_KEY not in repr(vars(embedder))


def test_batches_are_cut_by_estimated_tokens_and_a_long_text_goes_alone() -> None:
    # 3 characters make one estimated token: 30 characters = 10 tokens.
    short = "x" * 30
    too_long = "y" * 3 * 50

    batches = split_by_estimated_tokens(
        [short, short, too_long, short], max_count=10, max_tokens=25
    )

    assert batches == [[short, short], [too_long], [short]]
    assert split_by_estimated_tokens([], max_count=10, max_tokens=25) == []


def test_free_tier_batch_of_typical_chunks_stays_under_the_request_token_budget() -> None:
    chunk = "x" * 1_200  # about 400 tokens, a typical chunk
    limit = VOYAGE_FREE_TIER.max_tokens_per_request
    batches = split_by_estimated_tokens([chunk] * 40, VOYAGE_BATCH_SIZE, limit)

    assert all(len(batch) * 400 <= limit for batch in batches)
    assert sum(len(batch) for batch in batches) == 40


def test_tier_1_sends_full_batches_of_typical_chunks_and_paces_far_faster() -> None:
    chunk = "x" * 1_200  # about 400 tokens, a typical chunk
    batches = split_by_estimated_tokens(
        [chunk] * 64, VOYAGE_BATCH_SIZE, VOYAGE_TIER_1.max_tokens_per_request
    )

    assert [len(batch) for batch in batches] == [VOYAGE_BATCH_SIZE, VOYAGE_BATCH_SIZE]
    assert VOYAGE_TIER_1.seconds_between_requests < 1
    assert VOYAGE_FREE_TIER.seconds_between_requests == 21


def test_pacer_spaces_requests_and_counts_the_wait() -> None:
    pacer, clock = make_pacer(seconds_between_requests=21.0)

    pacer.wait_turn()
    clock.now += 5.0  # the request itself took 5 seconds
    pacer.wait_turn()
    clock.now += 30.0  # a long gap: no wait is needed
    pacer.wait_turn()

    assert clock.sleeps == [16.0]
    assert pacer.waited_seconds == 16.0


def test_the_paid_mode_paces_at_tier_1_by_default() -> None:
    embedder = VoyageEmbedder(SecretStr(API_KEY))

    assert embedder.pacer is get_shared_pacer(VOYAGE_TIER_1)
    assert embedder.model_name == "voyage:voyage-4"
    embedder.close()
