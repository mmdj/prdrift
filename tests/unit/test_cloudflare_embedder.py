"""Tests for the Cloudflare Workers AI embedder, with a fake transport and no network."""

import json
import math

import httpx
import pytest
from pydantic import SecretStr

from prdrift.adapters.retrieval.cloudflare_embedder import (
    BGE_M3_VECTOR_SIZE,
    CLOUDFLARE_MODEL_NAME,
    CLOUDFLARE_MODEL_REVISION,
    MAX_CHARACTERS_PER_REQUEST,
    MAX_TEXTS_PER_REQUEST,
    QWEN3_CLOUDFLARE_MODEL_NAME,
    QWEN3_MAX_TEXT_BYTES,
    QWEN3_MAX_TEXTS_PER_REQUEST,
    QWEN3_ON_CLOUDFLARE,
    QWEN3_QUERY_INSTRUCTION,
    CloudflareEmbedder,
    split_into_batches,
)
from prdrift.adapters.retrieval.tree_sitter_chunker import chunk_source_file
from prdrift.application.embedder import BadVectorError, EmbeddingServiceError, VectorSizeError
from prdrift.domain.code_chunks import count_utf8_bytes, make_search_text

API_TOKEN = "test-token-not-real-0123456789"
ACCOUNT_ID = "0123456789abcdef0123456789abcdef"


def make_vector(seed: int, length: float = 1.0) -> list[float]:
    """Return a vector of BGE_M3_VECTOR_SIZE numbers that points one way per seed."""
    vector = [0.0] * BGE_M3_VECTOR_SIZE
    vector[seed % BGE_M3_VECTOR_SIZE] = length
    return vector


def make_answer(vectors: list[list[float]]) -> dict:
    """Return a successful Workers AI answer in the shape seen on 2026-12-06."""
    return {
        "result": {
            "meta": {"cost_metric_name_1": "input_tokens", "cost_metric_value_1": 22},
            "data": vectors,
            "shape": [len(vectors), BGE_M3_VECTOR_SIZE],
            "pooling": "cls",
        },
        "success": True,
        "errors": [],
        "messages": [],
    }


def read_texts(body: dict) -> list[str]:
    """Return the texts of a request body: bge-m3 sends "text", Qwen3 "queries" or "documents"."""
    for field_name in ("text", "queries", "documents"):
        if field_name in body:
            return body[field_name]
    raise AssertionError(f"no texts in the request body: {sorted(body)}")


class FakeWorkersAI:
    """Answers each request with one vector per text; the vector depends on the text."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.seed_by_text: dict[str, int] = {}

    def sent_texts(self) -> list[list[str]]:
        return [read_texts(json.loads(request.content)) for request in self.requests]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        texts = read_texts(json.loads(request.content))
        vectors = []
        for text in texts:
            seed = self.seed_by_text.setdefault(text, len(self.seed_by_text))
            vectors.append(make_vector(seed))
        return httpx.Response(200, json=make_answer(vectors))


def make_embedder(handler) -> CloudflareEmbedder:
    return CloudflareEmbedder(
        SecretStr(API_TOKEN), ACCOUNT_ID, transport=httpx.MockTransport(handler)
    )


def make_qwen3_embedder(handler, text_role) -> CloudflareEmbedder:
    return CloudflareEmbedder(
        SecretStr(API_TOKEN),
        ACCOUNT_ID,
        transport=httpx.MockTransport(handler),
        model=QWEN3_ON_CLOUDFLARE,
        text_role=text_role,
    )


def answer_with(status_code: int, body: dict | None = None, text: str | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if text is not None:
            return httpx.Response(status_code, text=text)
        return httpx.Response(status_code, json=body)

    return handler


def embed_and_catch(handler) -> EmbeddingServiceError:
    with pytest.raises(EmbeddingServiceError) as caught:
        make_embedder(handler).embed(["The discount is capped at 50 percent."])
    assert API_TOKEN not in str(caught.value)
    assert "\n" not in str(caught.value)
    return caught.value


def test_cloudflares_own_error_text_is_not_in_the_public_reason():
    def handler(request):
        errors = [{"code": 5006, "message": "bad input of account 01madeup"}]
        return httpx.Response(400, json={"errors": errors, "success": False})

    error = embed_and_catch(handler)

    assert "01madeup" in str(error)
    assert error.public_reason == "the embedding service gave no usable answer"


def test_the_model_has_its_own_name_revision_and_size():
    embedder = make_embedder(FakeWorkersAI())

    assert embedder.model_name == "cloudflare:@cf/baai/bge-m3" == CLOUDFLARE_MODEL_NAME
    assert embedder.model_revision == CLOUDFLARE_MODEL_REVISION
    assert embedder.vector_size == 1024


def test_no_texts_send_no_request():
    service = FakeWorkersAI()

    assert make_embedder(service).embed([]) == []
    assert service.requests == []


def test_one_text_is_sent_with_the_token_and_without_truncation():
    service = FakeWorkersAI()

    vectors = make_embedder(service).embed(["The discount is capped at 50 percent."])

    assert len(vectors) == 1
    assert len(vectors[0]) == BGE_M3_VECTOR_SIZE
    request = service.requests[0]
    assert request.method == "POST"
    assert str(request.url) == (
        f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/run/@cf/baai/bge-m3"
    )
    assert request.headers["Authorization"] == f"Bearer {API_TOKEN}"
    assert json.loads(request.content) == {
        "text": ["The discount is capped at 50 percent."],
        "truncate_inputs": False,
    }


def test_vectors_come_back_with_length_one():
    def handler(request):
        return httpx.Response(200, json=make_answer([make_vector(3, length=0.9998)]))

    vector = make_embedder(handler).embed(["text"])[0]

    assert math.isclose(math.sqrt(sum(number * number for number in vector)), 1.0)


def test_equal_texts_are_sent_once_and_keep_their_places():
    service = FakeWorkersAI()

    vectors = make_embedder(service).embed(["a = 1", "b = 2", "a = 1"])

    assert service.sent_texts() == [["a = 1", "b = 2"]]
    assert vectors[0] == vectors[2]
    assert vectors[0] != vectors[1]


def test_a_returned_vector_is_a_copy_for_each_duplicate():
    vectors = make_embedder(FakeWorkersAI()).embed(["a = 1", "a = 1"])

    vectors[0][0] = 42.0

    assert vectors[1][0] != 42.0


def test_blank_texts_get_zero_vectors_and_are_not_sent():
    service = FakeWorkersAI()

    vectors = make_embedder(service).embed(["", "   ", "a = 1"])

    assert service.sent_texts() == [["a = 1"]]
    assert vectors[0] == [0.0] * BGE_M3_VECTOR_SIZE
    assert vectors[1] == [0.0] * BGE_M3_VECTOR_SIZE


def test_only_blank_texts_send_no_request():
    service = FakeWorkersAI()

    vectors = make_embedder(service).embed(["", "\n"])

    assert service.requests == []
    assert vectors == [[0.0] * BGE_M3_VECTOR_SIZE] * 2


def test_more_texts_than_one_request_holds_are_split_in_order():
    service = FakeWorkersAI()
    texts = [f"value_{number} = {number}" for number in range(250)]

    vectors = make_embedder(service).embed(texts)

    assert [len(batch) for batch in service.sent_texts()] == [MAX_TEXTS_PER_REQUEST, 100, 50]
    assert [text for batch in service.sent_texts() for text in batch] == texts
    for text, vector in zip(texts, vectors, strict=True):
        assert vector == make_vector(service.seed_by_text[text])


@pytest.mark.parametrize(("text_count", "batch_sizes"), [(99, [99]), (100, [100]), (101, [100, 1])])
def test_a_request_holds_at_most_100_texts(text_count, batch_sizes):
    texts = [f"t{number}" for number in range(text_count)]

    assert [len(batch) for batch in split_into_batches(texts)] == batch_sizes


def test_a_request_holds_at_most_the_character_limit():
    # 12 chunks of 4000 characters fill 48,000 of the 50,000; the 13th starts a new request.
    texts = [f"{number:02d}" + "x" * 3998 for number in range(13)]

    batches = split_into_batches(texts)

    assert [len(batch) for batch in batches] == [12, 1]
    assert all(sum(map(len, batch)) <= MAX_CHARACTERS_PER_REQUEST for batch in batches)
    assert [text for batch in batches for text in batch] == texts


def test_texts_that_reach_the_character_limit_exactly_share_one_request():
    texts = ["a" * (MAX_CHARACTERS_PER_REQUEST - 10), "b" * 10]

    assert split_into_batches(texts) == [texts]


def test_a_text_over_the_character_limit_is_sent_alone():
    huge = "x" * (MAX_CHARACTERS_PER_REQUEST + 1)

    assert split_into_batches(["a", huge, "b"]) == [["a"], [huge], ["b"]]


def test_long_texts_are_sent_in_several_requests():
    service = FakeWorkersAI()
    texts = [f"def step_{number}():\n" + "    total = 1\n" * 300 for number in range(30)]

    vectors = make_embedder(service).embed(texts)

    assert len(service.requests) > 1
    assert all(sum(map(len, batch)) <= MAX_CHARACTERS_PER_REQUEST for batch in service.sent_texts())
    for text, vector in zip(texts, vectors, strict=True):
        assert vector == make_vector(service.seed_by_text[text])


def test_a_lone_surrogate_is_sent_as_a_question_mark():
    service = FakeWorkersAI()

    vectors = make_embedder(service).embed(["total = '\udcff'"])

    assert service.sent_texts() == [["total = '?'"]]
    assert len(vectors[0]) == BGE_M3_VECTOR_SIZE


def test_hebrew_and_other_non_ascii_text_is_sent_unchanged():
    service = FakeWorkersAI()
    texts = [
        "\u05d4\u05d4\u05e0\u05d7\u05d4 \u05de\u05d5\u05d2\u05d1\u05dc\u05ea",
        "gr\u00f6\u00dfe \u2264 50",
    ]

    make_embedder(service).embed(texts)

    assert service.sent_texts() == [texts]


def test_a_vector_of_the_wrong_size_is_refused():
    def handler(request):
        return httpx.Response(200, json=make_answer([[1.0, 0.0, 0.0]]))

    with pytest.raises(VectorSizeError):
        make_embedder(handler).embed(["text"])


def test_a_vector_with_nan_is_refused():
    vector = make_vector(1)
    vector[5] = float("nan")

    def handler(request):
        # json.dumps writes NaN, which json.loads and the answer model both accept.
        return httpx.Response(200, content=json.dumps(make_answer([vector])))

    with pytest.raises(BadVectorError):
        make_embedder(handler).embed(["text"])


def test_fewer_vectors_than_texts_are_refused():
    def handler(request):
        return httpx.Response(200, json=make_answer([make_vector(1)]))

    with pytest.raises(BadVectorError):
        make_embedder(handler).embed(["first", "second"])


@pytest.mark.parametrize("error_code", [3036, 4006])
def test_the_used_up_daily_allowance_is_named(error_code):
    body = {
        "errors": [{"code": error_code, "message": "Account limited"}],
        "success": False,
        "result": None,
    }

    error = embed_and_catch(answer_with(429, body))

    assert "daily free allowance" in str(error)
    assert "00:00 UTC" in str(error)
    assert f"code {error_code}" in str(error)
    assert error.public_reason == "the daily allowance of the embedding service is used up"


def test_another_429_is_a_busy_service():
    body = {"errors": [{"code": 3040, "message": "Out of capacity"}], "success": False}

    error = embed_and_catch(answer_with(429, body))

    assert "HTTP 429" in str(error)
    assert "try again later" in str(error)


@pytest.mark.parametrize("status_code", [401, 403])
def test_a_refused_token_names_the_settings_but_not_the_token(status_code):
    body = {"errors": [{"code": 10000, "message": "Authentication error"}], "success": False}

    error = embed_and_catch(answer_with(status_code, body))

    assert "PRDRIFT_CLOUDFLARE_API_TOKEN" in str(error)


@pytest.mark.parametrize("status_code", [500, 502, 503])
def test_a_server_error_asks_to_try_again(status_code):
    error = embed_and_catch(answer_with(status_code, text="<html>Bad gateway</html>"))

    assert f"HTTP {status_code}" in str(error)


def test_another_refusal_shows_cloudflares_reason_on_one_line():
    body = {
        "errors": [{"code": 8007, "message": "AiError: text[0]\nis too long"}],
        "success": False,
    }

    error = embed_and_catch(answer_with(400, body))

    assert "HTTP 400" in str(error)
    assert "text[0] is too long" in str(error)


def test_a_refusal_without_json_still_gives_one_line():
    error = embed_and_catch(answer_with(400, text="Bad Request"))

    assert "no error details" in str(error)


def test_a_timeout_is_one_line():
    def handler(request):
        raise httpx.ReadTimeout("timed out", request=request)

    error = embed_and_catch(handler)

    assert "did not answer" in str(error)


def test_no_network_is_one_line():
    def handler(request):
        raise httpx.ConnectError("connection refused", request=request)

    error = embed_and_catch(handler)

    assert "ConnectError" in str(error)


def test_an_answer_that_is_not_json_is_refused():
    error = embed_and_catch(answer_with(200, text="<html>login</html>"))

    assert "without a list of vectors" in str(error)


def test_an_answer_without_vectors_is_refused():
    error = embed_and_catch(answer_with(200, {"result": {"response": None}, "success": True}))

    assert "without a list of vectors" in str(error)


@pytest.mark.parametrize(
    ("api_token", "account_id"),
    [
        ("", ACCOUNT_ID),
        (API_TOKEN, ""),
        (API_TOKEN, "0123456789ABCDEF0123456789ABCDEF"),
        (API_TOKEN, "0123456789abcdef/../other-account"),
        (API_TOKEN, "0123456789abcdef0123456789abcdef\n"),
    ],
)
def test_missing_or_malformed_settings_fail_before_any_request(api_token, account_id):
    with pytest.raises(ValueError) as caught:
        CloudflareEmbedder(SecretStr(api_token), account_id)

    assert API_TOKEN not in str(caught.value)


def test_the_token_is_not_shown_when_the_embedder_is_printed():
    embedder = make_embedder(FakeWorkersAI())

    assert API_TOKEN not in repr(vars(embedder))


# --- What a call sent, for the ledger -----------------------------------------------------------


def test_usage_counts_the_texts_sent_and_cloudflares_tokens_per_request():
    service = FakeWorkersAI()
    texts = [f"text {number}" for number in range(MAX_TEXTS_PER_REQUEST + 1)]

    embedded = make_embedder(service).embed_and_count([*texts, texts[0], "   "])

    assert len(service.requests) == 2
    # The repeat and the blank text are not sent, so they are not counted.
    assert embedded.usage.text_count == MAX_TEXTS_PER_REQUEST + 1
    # Every fake answer says 22 input tokens.
    assert embedded.usage.input_tokens == 2 * 22
    assert embedded.usage.token_count_note is None
    assert len(embedded.vectors) == MAX_TEXTS_PER_REQUEST + 3


def test_an_answer_without_a_token_count_is_counted_by_utf8_bytes_and_says_so():
    def answer_without_meta(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.content)["text"]
        body = make_answer([make_vector(seed) for seed in range(len(texts))])
        del body["result"]["meta"]
        return httpx.Response(200, json=body)

    embedded = make_embedder(answer_without_meta).embed_and_count(
        ["abc", "\u05e9\u05dc\u05d5\u05dd"]
    )

    # Four Hebrew letters are eight bytes: a byte-level tokenizer may make a token of each.
    assert embedded.usage.input_tokens == 3 + 8
    assert embedded.usage.token_count_note is not None
    assert "estimated" in embedded.usage.token_count_note


def test_no_texts_count_nothing():
    embedded = make_embedder(FakeWorkersAI()).embed_and_count([])

    assert embedded.vectors == []
    assert (embedded.usage.text_count, embedded.usage.input_tokens) == (0, 0)


def test_qwen3_has_its_own_name_and_size():
    embedder = make_qwen3_embedder(FakeWorkersAI(), "query")

    assert embedder.model_name == "cloudflare:@cf/qwen/qwen3-embedding-0.6b"
    assert embedder.model_name == QWEN3_CLOUDFLARE_MODEL_NAME
    assert embedder.model_revision == CLOUDFLARE_MODEL_REVISION
    assert embedder.vector_size == 1024


def test_qwen3_sends_queries_with_the_measured_instruction():
    service = FakeWorkersAI()

    make_qwen3_embedder(service, "query").embed(["The discount is capped at 50 percent."])

    request = service.requests[0]
    assert str(request.url) == (
        f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}"
        "/ai/run/@cf/qwen/qwen3-embedding-0.6b"
    )
    assert json.loads(request.content) == {
        "queries": ["The discount is capped at 50 percent."],
        "instruction": QWEN3_QUERY_INSTRUCTION,
    }


def test_qwen3_sends_code_as_documents_without_an_instruction():
    service = FakeWorkersAI()

    make_qwen3_embedder(service, "passage").embed(["def cap_discount(price): ..."])

    assert json.loads(service.requests[0].content) == {
        "documents": ["def cap_discount(price): ..."]
    }


@pytest.mark.parametrize(
    ("text_count", "batch_sizes"), [(32, [32]), (33, [32, 1]), (65, [32, 32, 1])]
)
def test_qwen3_sends_at_most_32_texts_a_request_in_order(text_count, batch_sizes):
    service = FakeWorkersAI()
    texts = [f"value_{number} = {number}" for number in range(text_count)]

    vectors = make_qwen3_embedder(service, "passage").embed(texts)

    assert QWEN3_MAX_TEXTS_PER_REQUEST == 32
    assert [len(batch) for batch in service.sent_texts()] == batch_sizes
    assert [text for batch in service.sent_texts() for text in batch] == texts
    for text, vector in zip(texts, vectors, strict=True):
        assert vector == make_vector(service.seed_by_text[text])


def test_a_qwen3_answer_without_a_token_count_is_estimated():
    def handler(request):
        texts = read_texts(json.loads(request.content))
        # The Qwen3 output schema has only "data" and "shape" (Cloudflare docs, 2026-12-18).
        return httpx.Response(
            200,
            json={"result": {"data": [make_vector(0)] * len(texts), "shape": [len(texts), 1024]}},
        )

    embedded = make_qwen3_embedder(handler, "passage").embed_and_count(["abc", "de"])

    assert embedded.usage.input_tokens == 5
    assert embedded.usage.token_count_note is not None


def test_an_unknown_text_role_is_refused_before_any_request():
    with pytest.raises(ValueError, match="text_role"):
        make_qwen3_embedder(FakeWorkersAI(), "question")


def test_qwen3_sends_a_text_of_exactly_the_byte_limit():
    service = FakeWorkersAI()

    make_qwen3_embedder(service, "passage").embed(["x" * QWEN3_MAX_TEXT_BYTES])

    assert len(service.requests) == 1


def test_qwen3_refuses_a_text_over_the_byte_limit_before_any_request():
    service = FakeWorkersAI()
    long_text = "x" * (QWEN3_MAX_TEXT_BYTES + 1)

    with pytest.raises(EmbeddingServiceError, match="8,193 bytes") as caught:
        make_qwen3_embedder(service, "passage").embed(["short", long_text])

    assert service.requests == []
    assert long_text not in str(caught.value)


def test_qwen3_counts_the_byte_limit_in_utf8_not_in_letters():
    # 4,097 Hebrew letters are 8,194 bytes: under the limit in letters, over it in bytes.
    hebrew_text = "\u05e9" * 4_097

    with pytest.raises(EmbeddingServiceError, match="8,194 bytes"):
        make_qwen3_embedder(FakeWorkersAI(), "query").embed([hebrew_text])


def test_bge_m3_has_no_byte_limit_of_its_own():
    # bge-m3 is sent with truncate_inputs false: Cloudflare itself refuses a text it would cut.
    service = FakeWorkersAI()

    make_embedder(service).embed(["x" * (QWEN3_MAX_TEXT_BYTES + 1)])

    assert len(service.requests) == 1


def test_a_cjk_file_cut_to_the_qwen3_byte_limit_is_embedded_whole():
    # One function of 3,026 CJK characters: under the 4,000-character cap, but 9,051 bytes with
    # its header line, which Qwen3 would refuse together with every other chunk of the call.
    body = "\n".join(f"    # {'\u6f22' * 56}" for _ in range(50))
    source = f"def describe_order():\n{body}\n    return None\n"
    service = FakeWorkersAI()
    embedder = make_qwen3_embedder(service, "passage")
    chunks = chunk_source_file("src/orders.py", source)
    assert any(count_utf8_bytes(make_search_text(chunk)) > QWEN3_MAX_TEXT_BYTES for chunk in chunks)
    with pytest.raises(EmbeddingServiceError, match="nothing was sent"):
        embedder.embed([make_search_text(chunk) for chunk in chunks])

    fitted_chunks = chunk_source_file(
        "src/orders.py", source, max_search_text_bytes=embedder.max_text_bytes
    )
    vectors = embedder.embed([make_search_text(chunk) for chunk in fitted_chunks])

    assert len(vectors) == len(fitted_chunks) > len(chunks)
    assert all(
        count_utf8_bytes(text) <= QWEN3_MAX_TEXT_BYTES
        for batch in service.sent_texts()
        for text in batch
    )
