"""Tests for the Voyage embedder, the query task line and the rerankers of the retrieval experiments."""

import json
from collections.abc import Sequence
from pathlib import Path

import httpx
import pytest

from experiments.retrieval_models import (
    BGE_RERANKER_MODEL,
    QWEN3_RERANKER_MODEL,
    VOYAGE_BATCH_SIZE,
    VOYAGE_MAX_TOKENS_PER_REQUEST,
    CrossEncoderReranker,
    InstructedQueryEmbedder,
    Qwen3Reranker,
    RequestPacer,
    RerankScores,
    VoyageEmbedder,
    find_model_revision,
    hash_pair,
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
    batches = split_into_batches([chunk] * 40, VOYAGE_BATCH_SIZE, VOYAGE_MAX_TOKENS_PER_REQUEST)

    assert all(len(batch) * 400 <= VOYAGE_MAX_TOKENS_PER_REQUEST for batch in batches)
    assert sum(len(batch) for batch in batches) == 40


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
