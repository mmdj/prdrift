"""Tests for the Voyage embedder, the query task line and the rerankers of the retrieval experiments."""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest

from experiments.retrieval_models import (
    BGE_RERANKER_MODEL,
    CLOUDFLARE_RERANKER_MODEL,
    QWEN3_RERANKER_MODEL,
    VOYAGE_BATCH_SIZE,
    VOYAGE_FREE_TIER,
    VOYAGE_RERANKER_MODEL,
    VOYAGE_TIER_1,
    CloudflareReranker,
    CrossEncoderReranker,
    InstructedQueryEmbedder,
    Qwen3Reranker,
    RequestPacer,
    RerankScores,
    VoyageEmbedder,
    VoyageReranker,
    find_model_revision,
    hash_pair,
    is_remote_reranker,
    make_reranker,
    rerank_top,
    split_into_batches,
)
from tests.fakes import FakeEmbedder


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


def make_voyage_embedder(
    client: httpx.Client, pacer: RequestPacer | None = None, model_name: str = "voyage:voyage-4"
) -> VoyageEmbedder:
    """Return a Voyage embedder for documents on a fake API and a pacer that never waits."""
    return VoyageEmbedder(
        "secret-key", model_name, "document", client=client, pacer=pacer or make_pacer()[0]
    )


def make_voyage_client(
    requests: list[dict[str, object]],
    status_code: int = 200,
    drop_one: bool = False,
    rate_limited_answers: int = 0,
    retry_after: str | None = None,
) -> httpx.Client:
    """Return an HTTP client whose fake Voyage API answers with index-shuffled vectors.

    The first rate_limited_answers requests get HTTP 429, with retry_after in its header.
    """

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append({"body": body, "authorization": request.headers["Authorization"]})
        if len(requests) <= rate_limited_answers:
            headers = {} if retry_after is None else {"Retry-After": retry_after}
            return httpx.Response(429, headers=headers, text="rate limit")
        if status_code != 200:
            return httpx.Response(status_code, text="invalid api key")
        rows = [
            {"index": index, "embedding": [float(index), float(len(text))]}
            for index, text in enumerate(body["input"])
        ]
        if drop_one:
            rows = rows[1:]
        # The API may return rows in any order; the index says which text each one is.
        return httpx.Response(200, json={"data": list(reversed(rows))})

    return httpx.Client(transport=httpx.MockTransport(answer))


def test_voyage_sends_model_and_input_type_and_keeps_input_order() -> None:
    requests: list[dict[str, object]] = []
    embedder = make_voyage_embedder(make_voyage_client(requests), model_name="voyage:voyage-code-4")

    vectors = embedder.embed(["a", "bb", "ccc"])

    assert vectors == [[0.0, 1.0], [1.0, 2.0], [2.0, 3.0]]
    assert requests[0]["body"] == {
        "input": ["a", "bb", "ccc"],
        "model": "voyage-code-4",
        "input_type": "document",
    }
    assert requests[0]["authorization"] == "Bearer secret-key"
    assert embedder.model_revision == "voyage-code-4"
    assert embedder.vector_size == 2


def test_voyage_sends_long_lists_in_batches() -> None:
    requests: list[dict[str, object]] = []
    embedder = make_voyage_embedder(make_voyage_client(requests))

    vectors = embedder.embed([f"text {index}" for index in range(VOYAGE_BATCH_SIZE + 1)])

    assert len(vectors) == VOYAGE_BATCH_SIZE + 1
    assert [len(request["body"]["input"]) for request in requests] == [VOYAGE_BATCH_SIZE, 1]  # type: ignore[index]


def test_voyage_http_error_names_the_status_and_never_the_key() -> None:
    embedder = make_voyage_embedder(make_voyage_client([], status_code=401))

    with pytest.raises(RuntimeError, match="HTTP 401: invalid api key") as error:
        embedder.embed(["a"])

    assert "secret-key" not in str(error.value)


def test_voyage_answer_with_a_missing_vector_is_an_error() -> None:
    embedder = make_voyage_embedder(make_voyage_client([], drop_one=True))

    with pytest.raises(RuntimeError, match="1 vectors for 2 texts"):
        embedder.embed(["a", "b"])


def test_batches_are_cut_by_estimated_tokens_and_a_long_text_goes_alone() -> None:
    # 3 characters make one estimated token: 30 characters = 10 tokens.
    short = "x" * 30
    too_long = "y" * 3 * 50

    batches = split_into_batches([short, short, too_long, short], max_count=10, max_tokens=25)

    assert batches == [[short, short], [too_long], [short]]
    assert split_into_batches([], max_count=10, max_tokens=25) == []


def test_free_tier_batch_of_typical_chunks_stays_under_the_request_token_budget() -> None:
    chunk = "x" * 1_200  # about 400 tokens, a typical chunk
    limit = VOYAGE_FREE_TIER.max_tokens_per_request
    batches = split_into_batches([chunk] * 40, VOYAGE_BATCH_SIZE, limit)

    assert all(len(batch) * 400 <= limit for batch in batches)
    assert sum(len(batch) for batch in batches) == 40


def test_tier_1_sends_full_batches_of_typical_chunks_and_paces_far_faster() -> None:
    chunk = "x" * 1_200  # about 400 tokens, a typical chunk
    batches = split_into_batches(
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


def test_voyage_waits_out_a_rate_limit_and_retries() -> None:
    requests: list[dict[str, object]] = []
    pacer, clock = make_pacer()
    client = make_voyage_client(requests, rate_limited_answers=2, retry_after="7")

    vectors = make_voyage_embedder(client, pacer).embed(["a"])

    assert vectors == [[0.0, 1.0]]
    assert len(requests) == 3
    assert clock.sleeps == [7.0, 7.0]


def test_voyage_rate_limit_without_retry_after_waits_a_minute() -> None:
    pacer, clock = make_pacer()
    client = make_voyage_client([], rate_limited_answers=1)

    make_voyage_embedder(client, pacer).embed(["a"])

    assert clock.sleeps == [60.0]


def test_voyage_gives_up_after_the_retry_limit() -> None:
    requests: list[dict[str, object]] = []
    client = make_voyage_client(requests, rate_limited_answers=100)

    pacer, clock = make_pacer()

    with pytest.raises(RuntimeError, match="HTTP 429"):
        make_voyage_embedder(client, pacer).embed(["a"])

    assert len(requests) == 5
    # No wait after the last try: it would only delay the error.
    assert clock.sleeps == [60.0] * 4


@pytest.mark.parametrize(
    ("model_name", "input_type", "message"),
    [
        ("voyage-4", "query", "starts with"),
        ("voyage:voyage-4", "passage", "input_type"),
    ],
)
def test_voyage_refuses_a_bad_model_name_or_input_type(
    model_name: str, input_type: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        VoyageEmbedder("key", model_name, input_type)


def test_task_line_goes_before_every_query() -> None:
    inner = FakeEmbedder()
    embedder = InstructedQueryEmbedder(inner, "Find the code")

    embedder.embed(["refuse bad keys"])

    assert inner.calls == [["Instruct: Find the code\nQuery:refuse bad keys"]]
    assert embedder.model_name == inner.model_name
    assert embedder.model_revision == inner.model_revision


class CountingReranker:
    """Scores a document by how many times the query's first word appears in it."""

    def __init__(self, model_name: str = "counting-reranker", settings: str = "float32") -> None:
        self.model_name = model_name
        self.settings = settings
        self.calls: list[list[str]] = []

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        self.calls.append(list(documents))
        word = query.split()[0]
        return [float(document.count(word)) for document in documents]


def test_rerank_reorders_only_the_top_and_keeps_ties_in_first_order(tmp_path: Path) -> None:
    texts = ["key", "key key key", "nothing", "key", "key key key key"]
    scores = RerankScores(CountingReranker(), directory=tmp_path)

    reranked = rerank_top([2, 0, 3, 1, 4], "key", texts, scores, depth=4)

    # Inside the top 4: 1 (3 matches), then 0 and 3 (one each, first order kept), then 2.
    # Candidate 4 matches best but sits below the depth, so it keeps its last place.
    assert reranked == [1, 0, 3, 2, 4]


def test_saved_scores_are_never_asked_twice(tmp_path: Path) -> None:
    reranker = CountingReranker()
    texts = ["key", "key key"]
    rerank_top([0, 1], "key", texts, RerankScores(reranker, directory=tmp_path))

    rerank_top([0, 1], "key", texts, RerankScores(reranker, directory=tmp_path))

    assert reranker.calls == [["key", "key key"]]


@pytest.mark.parametrize(
    ("model_name", "file_name"),
    [
        # A ":" in a file name is an NTFS stream on Windows: the scores would hide in a file "voyage".
        ("voyage:rerank-3", "voyage_rerank-3.jsonl"),
        ("cloudflare:@cf/baai/bge-reranker-base", "cloudflare_cf_baai_bge-reranker-base.jsonl"),
        # Local models keep the file names their saved scores already have.
        ("BAAI/bge-reranker-v2-m3", "BAAI_bge-reranker-v2-m3.jsonl"),
    ],
)
def test_scores_are_saved_in_a_plain_file_named_after_the_model(
    tmp_path: Path, model_name: str, file_name: str
) -> None:
    reranker = CountingReranker(model_name)
    rerank_top([0, 1], "key", ["key", "key key"], RerankScores(reranker, directory=tmp_path))

    rerank_top([0, 1], "key", ["key", "key key"], RerankScores(reranker, directory=tmp_path))

    assert [path.name for path in tmp_path.iterdir()] == [file_name]
    assert reranker.calls == [["key", "key key"]]


def test_scores_of_another_reranker_are_not_reused(tmp_path: Path) -> None:
    rerank_top([0], "key", ["key"], RerankScores(CountingReranker("first"), directory=tmp_path))
    second = CountingReranker("second")

    rerank_top([0], "key", ["key"], RerankScores(second, directory=tmp_path))

    assert second.calls == [["key"]]
    assert hash_pair("first", "s", "key", "key") != hash_pair("second", "s", "key", "key")


def test_scores_made_with_other_settings_are_not_reused(tmp_path: Path) -> None:
    bfloat16 = CountingReranker("same-name", settings="bfloat16")
    rerank_top([0], "key", ["key"], RerankScores(bfloat16, directory=tmp_path))
    float32 = CountingReranker("same-name", settings="float32")

    rerank_top([0], "key", ["key"], RerankScores(float32, directory=tmp_path))

    assert float32.calls == [["key"]]


def test_pair_key_cannot_be_forged_by_moving_text_between_its_parts() -> None:
    assert hash_pair("m", "s", "a\nb", "c") != hash_pair("m", "s", "a", "b\nc")
    assert hash_pair("m", "s\nq", "d", "e") != hash_pair("m", "s", "q\nd", "e")


def test_each_new_score_is_saved_with_its_share_of_the_time(tmp_path: Path) -> None:
    readings = iter([10.0, 16.0])
    scores = RerankScores(CountingReranker(), directory=tmp_path, clock=lambda: next(readings))

    scores.score("key", ["key", "key key", "none"])
    reloaded = RerankScores(CountingReranker(), directory=tmp_path)
    reloaded.load()

    # 6 seconds for 3 pairs: 2 seconds each, kept in the file for later runs.
    assert reloaded.find_seconds("key", ["key", "none", "never scored"]) == [2.0, 2.0]


def test_scores_saved_before_timing_have_no_seconds(tmp_path: Path) -> None:
    reranker = CountingReranker()
    key = hash_pair(reranker.model_name, reranker.settings, "key", "key")
    (tmp_path / "counting-reranker.jsonl").write_text(
        json.dumps({"key": key, "score": 1.0}) + "\n", encoding="utf-8"
    )
    scores = RerankScores(reranker, directory=tmp_path)

    assert scores.score("key", ["key"]) == [1.0]
    assert scores.find_seconds("key", ["key"]) == []
    assert reranker.calls == []


def test_a_cut_saved_score_is_scored_again(tmp_path: Path) -> None:
    reranker = CountingReranker()
    whole_key = hash_pair(reranker.model_name, reranker.settings, "key", "key")
    (tmp_path / "counting-reranker.jsonl").write_text(
        json.dumps({"key": whole_key, "score": 5.0}) + '\n{"key": "cut", "sco', encoding="utf-8"
    )
    scores = RerankScores(reranker, directory=tmp_path)

    assert scores.score("key", ["key", "key key"]) == [5.0, 2.0]
    assert reranker.calls == [["key key"]]
    assert RerankScores(reranker, directory=tmp_path).score("key", ["key key"]) == [2.0]


def test_model_revision_is_downloaded_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    downloaded: list[str] = []

    def describe_model(name: str) -> tuple[str, float]:
        if name not in downloaded:
            raise FileNotFoundError("not cached")
        return "abc123", 1.0

    monkeypatch.setattr("huggingface_hub.snapshot_download", downloaded.append)

    assert find_model_revision("org/reranker", describe_model) == "abc123"
    assert downloaded == ["org/reranker"]


def test_known_rerankers_are_made_lazily_and_unknown_ones_refused() -> None:
    assert isinstance(make_reranker(BGE_RERANKER_MODEL), CrossEncoderReranker)
    assert isinstance(make_reranker(QWEN3_RERANKER_MODEL), Qwen3Reranker)
    with pytest.raises(ValueError, match="unknown reranker"):
        make_reranker("some/reranker")


CLOUDFLARE_ACCOUNT_ID = "0123456789abcdef0123456789abcdef"


def test_cloud_rerankers_read_their_keys_and_need_a_reader() -> None:
    secrets = {
        "VOYAGE_API_KEY": "voyage-key",
        "PRDRIFT_CLOUDFLARE_API_TOKEN": "cloudflare-token",
        "PRDRIFT_CLOUDFLARE_ACCOUNT_ID": CLOUDFLARE_ACCOUNT_ID,
    }

    voyage = make_reranker(VOYAGE_RERANKER_MODEL, secrets.__getitem__)
    cloudflare = make_reranker(CLOUDFLARE_RERANKER_MODEL, secrets.__getitem__)

    assert isinstance(voyage, VoyageReranker)
    assert voyage.api_key == "voyage-key"
    assert isinstance(cloudflare, CloudflareReranker)
    assert CLOUDFLARE_ACCOUNT_ID in cloudflare.url
    assert is_remote_reranker(VOYAGE_RERANKER_MODEL)
    assert is_remote_reranker(CLOUDFLARE_RERANKER_MODEL)
    assert not is_remote_reranker(BGE_RERANKER_MODEL)
    with pytest.raises(ValueError, match="reader of its key"):
        make_reranker(VOYAGE_RERANKER_MODEL)


def make_voyage_rerank_client(
    requests: list[dict[str, Any]], status_code: int = 200, drop_one: bool = False
) -> httpx.Client:
    """Return an HTTP client whose fake Voyage rerank API scores a document by its length."""

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append({"url": str(request.url), "body": body})
        if status_code != 200:
            return httpx.Response(status_code, text="invalid api key")
        rows = [
            {"index": index, "relevance_score": len(document) / 1000}
            for index, document in enumerate(body["documents"])
        ]
        if drop_one:
            rows = rows[1:]
        # Voyage returns the rows sorted by score, not by index.
        rows.sort(key=lambda row: -float(row["relevance_score"]))
        return httpx.Response(200, json={"data": rows})

    return httpx.Client(transport=httpx.MockTransport(answer))


def test_voyage_reranker_keeps_input_order_and_sends_the_query() -> None:
    requests: list[dict[str, Any]] = []
    reranker = VoyageReranker(
        "secret-key", client=make_voyage_rerank_client(requests), pacer=make_pacer()[0]
    )

    scores = reranker.score("refuse bad keys", ["a", "abc", "ab"])

    assert scores == [0.001, 0.003, 0.002]
    assert requests[0]["url"] == "https://api.voyageai.com/v1/rerank"
    assert requests[0]["body"] == {
        "query": "refuse bad keys",
        "documents": ["a", "abc", "ab"],
        "model": "rerank-3",
    }
    assert reranker.settings == "rerank-3"


def test_voyage_reranker_counts_the_query_once_per_document_when_it_cuts_batches() -> None:
    requests: list[dict[str, Any]] = []
    reranker = VoyageReranker(
        "secret-key", client=make_voyage_rerank_client(requests), pacer=make_pacer()[0]
    )
    # 300 characters = 100 estimated tokens each; the query adds 1,000 tokens to every one.
    query = "q" * (1000 * 3)
    documents = ["d" * 300 for _ in range(5)]

    scores = reranker.score(query, documents)

    assert len(scores) == 5
    # 1,100 tokens a document against 3,333 a request: 3 documents, then 2.
    assert [len(request["body"]["documents"]) for request in requests] == [3, 2]


def test_voyage_reranker_errors_name_the_status_and_a_missing_score() -> None:
    error_client = make_voyage_rerank_client([], status_code=401)
    with pytest.raises(RuntimeError, match="HTTP 401") as raised:
        VoyageReranker("secret-key", client=error_client, pacer=make_pacer()[0]).score("q", ["a"])
    assert "secret-key" not in str(raised.value)

    short_client = make_voyage_rerank_client([], drop_one=True)
    with pytest.raises(RuntimeError, match="1 scores for 2 documents"):
        VoyageReranker("key", client=short_client, pacer=make_pacer()[0]).score("q", ["a", "b"])


class WaitingReranker(VoyageReranker):
    """A Voyage reranker whose every call spends 50 seconds waiting for the rate limit."""

    def __init__(self, pacer: RequestPacer) -> None:
        super().__init__("key", pacer=pacer)

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        self.pacer.wait(50.0)
        return [1.0 for _ in documents]


def test_rate_limit_waits_are_left_out_of_the_saved_time(tmp_path: Path) -> None:
    pacer, clock = make_pacer()
    scores = RerankScores(WaitingReranker(pacer), directory=tmp_path, clock=clock.read)

    scores.score("key", ["a", "b"])

    # The fake clock moved only by the 50-second wait: the reranker itself took no time.
    assert scores.find_seconds("key", ["a", "b"]) == [0.0, 0.0]


def make_cloudflare_reranker(
    requests: list[dict[str, Any]], status_code: int = 200, answer_ids: list[int] | None = None
) -> CloudflareReranker:
    """Return a Cloudflare reranker on a fake API that scores a context by its length."""

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(
            {"url": str(request.url), "body": body, "auth": request.headers["Authorization"]}
        )
        if status_code != 200:
            return httpx.Response(status_code, json={"success": False, "errors": []})
        ids = answer_ids if answer_ids is not None else list(range(len(body["contexts"])))
        # Cloudflare sorts the answer by score; the id says which context each row is.
        rows = sorted(
            ({"id": index, "score": len(body["contexts"][index]["text"]) / 10} for index in ids),
            key=lambda row: -row["score"],
        )
        return httpx.Response(200, json={"result": {"response": rows}, "success": True})

    return CloudflareReranker(
        "cloudflare-token", CLOUDFLARE_ACCOUNT_ID, transport=httpx.MockTransport(answer)
    )


def test_cloudflare_reranker_keeps_input_order_in_one_request() -> None:
    requests: list[dict[str, Any]] = []
    reranker = make_cloudflare_reranker(requests)

    scores = reranker.score("refuse bad keys", ["a", "abc", "ab"])

    assert scores == [0.1, 0.3, 0.2]
    assert len(requests) == 1
    assert requests[0]["url"].endswith(
        f"/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/run/@cf/baai/bge-reranker-base"
    )
    assert requests[0]["body"] == {
        "query": "refuse bad keys",
        "contexts": [{"text": "a"}, {"text": "abc"}, {"text": "ab"}],
        "top_k": 3,
    }
    assert requests[0]["auth"] == "Bearer cloudflare-token"
    assert reranker.settings == "cloudflare-2026-12 max 512 tokens"


def test_cloudflare_reranker_sends_nothing_for_no_documents() -> None:
    requests: list[dict[str, Any]] = []

    assert make_cloudflare_reranker(requests).score("q", []) == []
    assert requests == []


def test_cloudflare_reranker_errors_are_one_line_without_the_token() -> None:
    from prdrift.application.embedder import EmbeddingServiceError

    with pytest.raises(EmbeddingServiceError, match="refused the token") as raised:
        make_cloudflare_reranker([], status_code=401).score("q", ["a"])
    assert "cloudflare-token" not in str(raised.value)

    with pytest.raises(RuntimeError, match="1 scores for 2 documents"):
        make_cloudflare_reranker([], answer_ids=[1]).score("q", ["a", "b"])


def test_cloudflare_reranker_refuses_an_account_id_that_could_change_the_url() -> None:
    with pytest.raises(ValueError, match="32 hex characters"):
        CloudflareReranker("token", "../other-account")


def test_voyage_clients_of_one_tier_share_one_pacer_and_use_its_batch_limit() -> None:
    first = VoyageEmbedder("key", "voyage:voyage-4", "document", limits=VOYAGE_TIER_1)
    second = VoyageEmbedder("key", "voyage:voyage-code-4", "query", limits=VOYAGE_TIER_1)
    reranker = make_reranker(
        VOYAGE_RERANKER_MODEL, {"VOYAGE_API_KEY": "key"}.__getitem__, VOYAGE_TIER_1
    )
    free = VoyageEmbedder("key", "voyage:voyage-4", "document")

    assert first.pacer is second.pacer
    assert isinstance(reranker, VoyageReranker)
    assert reranker.pacer is first.pacer
    assert free.pacer is not first.pacer
    assert free.pacer.seconds_between_requests == VOYAGE_FREE_TIER.seconds_between_requests
    for client in (first, second, free):
        client.close()
