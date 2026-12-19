"""Tests for the query task line and the rerankers of the retrieval experiments.

The Voyage embedder moved to src/ and is tested in test_voyage_embedder.py.
"""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from experiments.retrieval_models import (
    InstructedQueryEmbedder,
    RerankScores,
    VoyageReranker,
    hash_pair,
    rerank_top,
)
from prdrift.adapters.retrieval.voyage_embedder import (
    VOYAGE_FREE_TIER,
    VOYAGE_TIER_1,
    RequestPacer,
    VoyageEmbedder,
)
from prdrift.application.embedder import EmbeddingServiceError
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
    with pytest.raises(EmbeddingServiceError, match="HTTP 401") as raised:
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


def test_voyage_clients_of_one_tier_share_one_pacer_and_use_its_batch_limit() -> None:
    key = SecretStr("key")
    first = VoyageEmbedder(key, "voyage:voyage-4", "passage", limits=VOYAGE_TIER_1)
    second = VoyageEmbedder(key, "voyage:voyage-code-4", "query", limits=VOYAGE_TIER_1)
    reranker = VoyageReranker("key", limits=VOYAGE_TIER_1)
    free = VoyageEmbedder(key, "voyage:voyage-4", "passage", limits=VOYAGE_FREE_TIER)

    assert first.pacer is second.pacer
    assert reranker.pacer is first.pacer
    assert free.pacer is not first.pacer
    assert free.pacer.seconds_between_requests == VOYAGE_FREE_TIER.seconds_between_requests
    for client in (first, second, free):
        client.close()
