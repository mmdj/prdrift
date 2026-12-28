"""Tests for the code of each requirement: the k nearest chunks of the PR (ADR-0025)."""

import json
from collections.abc import Sequence

import pytest

from prdrift.application.accounting import LOCAL_TENANT_ID, JsonLinesLedger
from prdrift.application.code_selection import (
    CodeSelection,
    hash_chunk,
    make_selection_record,
    select_code_for_requirements,
)
from prdrift.application.embedder import EmbeddingServiceError, SearchEmbedders
from prdrift.application.llm_client import LLMProviderError
from prdrift.application.search_queries import CodeSearchError, SearchQueryMaker
from prdrift.domain.code_chunks import CodeChunk, PullRequestChunk, make_search_text
from prdrift.domain.snapshot import compute_sha256
from tests.fakes import FakeEmbedder, FakeLLMClient, InMemorySearchQueryCache, make_requirement


def make_chunk(
    code: str, has_changed_lines: bool = False, path: str = "src/a.py", start_line: int = 1
) -> PullRequestChunk:
    chunk = CodeChunk(
        path=path,
        symbol_name=None,
        kind="window",
        start_line=start_line,
        end_line=start_line,
        text=code,
    )
    return PullRequestChunk(chunk=chunk, has_changed_lines=has_changed_lines)


def answer_with(english_text: str, keywords: Sequence[str] = ()) -> str:
    return json.dumps({"english_text": english_text, "keywords": list(keywords)})


def make_embedders() -> SearchEmbedders:
    # Two objects of one model, so each role's calls are seen apart.
    return SearchEmbedders(query_embedder=FakeEmbedder(), passage_embedder=FakeEmbedder())


def make_maker(llm_client: FakeLLMClient, tmp_path, cache=None) -> SearchQueryMaker:
    return SearchQueryMaker(
        tenant_id=LOCAL_TENANT_ID,
        cache=cache if cache is not None else InMemorySearchQueryCache(),
        llm_client=llm_client,
        run_id="run-1",
        ledger=JsonLinesLedger(tmp_path / "ledger.jsonl"),
        run_entries=[],
    )


def passage_calls(embedders: SearchEmbedders) -> list[list[str]]:
    assert isinstance(embedders.passage_embedder, FakeEmbedder)
    return embedders.passage_embedder.calls


def query_calls(embedders: SearchEmbedders) -> list[list[str]]:
    assert isinstance(embedders.query_embedder, FakeEmbedder)
    return embedders.query_embedder.calls


def test_each_requirement_gets_its_nearest_chunk_first(tmp_path):
    target = make_chunk("def apply_discount(): pass", path="src/billing.py")
    other = make_chunk("def send_mail(): pass", path="src/mail.py")
    # The fake embedder gives equal vectors only to equal texts, so an LLM answer equal to the
    # target's search text (and no keywords) makes the target the nearest chunk.
    llm_client = FakeLLMClient(answer_with(make_search_text(target.chunk)))
    embedders = make_embedders()

    selection = select_code_for_requirements(
        [make_requirement("REQ-001", text="The discount is capped.")],
        [other, target],
        embedders,
        make_maker(llm_client, tmp_path),
        chunks_per_requirement=1,
    )

    found = selection.found_chunks_by_requirement["REQ-001"]
    assert [result.pull_request_chunk for result in found] == [target]
    assert found[0].similarity == pytest.approx(1.0)
    assert selection.model_name == "fake-embedding-model"


def test_the_query_goes_to_the_query_embedder_and_the_code_to_the_passage_embedder(tmp_path):
    chunk = make_chunk("a = 1")
    llm_client = FakeLLMClient(answer_with("A rule.", ["rule_value"]))
    embedders = make_embedders()

    select_code_for_requirements(
        [make_requirement(text="Eine Regel.")],
        [chunk],
        embedders,
        make_maker(llm_client, tmp_path),
        20,
    )

    assert query_calls(embedders) == [["A rule.\nrule_value"]]
    assert passage_calls(embedders) == [["src/a.py :: top level\na = 1"]]


def test_two_requirements_that_share_a_chunk_embed_it_once(tmp_path):
    chunks = [make_chunk("a = 1"), make_chunk("b = 2", start_line=2)]
    embedders = make_embedders()

    selection = select_code_for_requirements(
        [make_requirement("REQ-001", text="First."), make_requirement("REQ-002", text="Second.")],
        chunks,
        embedders,
        make_maker(FakeLLMClient(answer_with("Any rule.")), tmp_path),
        chunks_per_requirement=2,
    )

    assert sum(len(call) for call in passage_calls(embedders)) == 2
    assert len(selection.found_chunks_by_requirement["REQ-001"]) == 2
    assert len(selection.found_chunks_by_requirement["REQ-002"]) == 2


def test_a_pull_request_without_code_makes_no_llm_call_and_embeds_nothing(tmp_path):
    llm_client = FakeLLMClient(answer_with("A rule."))
    embedders = make_embedders()

    selection = select_code_for_requirements(
        [make_requirement("REQ-001"), make_requirement("REQ-002", text="Other.")],
        [],
        embedders,
        make_maker(llm_client, tmp_path),
        chunks_per_requirement=20,
    )

    assert selection.found_chunks_by_requirement == {"REQ-001": [], "REQ-002": []}
    assert llm_client.call_count == 0
    assert query_calls(embedders) == []
    assert passage_calls(embedders) == []


def test_no_requirements_make_no_call_either(tmp_path):
    llm_client = FakeLLMClient(answer_with("A rule."))
    embedders = make_embedders()

    selection = select_code_for_requirements(
        [], [make_chunk("a = 1")], embedders, make_maker(llm_client, tmp_path), 20
    )

    assert selection.found_chunks_by_requirement == {}
    assert llm_client.call_count == 0
    assert passage_calls(embedders) == []


def test_a_pull_request_with_fewer_chunks_than_k_returns_them_all(tmp_path):
    chunks = [make_chunk(f"value_{number} = {number}", start_line=number) for number in range(1, 4)]

    selection = select_code_for_requirements(
        [make_requirement()],
        chunks,
        make_embedders(),
        make_maker(FakeLLMClient(answer_with("A rule.")), tmp_path),
        chunks_per_requirement=20,
    )

    found = selection.found_chunks_by_requirement["REQ-001"]
    assert sorted(result.pull_request_chunk.chunk.start_line for result in found) == [1, 2, 3]


def test_k_limits_the_chunks_of_each_requirement(tmp_path):
    chunks = [make_chunk(f"value_{number} = {number}", start_line=number) for number in range(1, 6)]

    selection = select_code_for_requirements(
        [make_requirement()],
        chunks,
        make_embedders(),
        make_maker(FakeLLMClient(answer_with("A rule.")), tmp_path),
        chunks_per_requirement=2,
    )

    assert len(selection.found_chunks_by_requirement["REQ-001"]) == 2


def test_a_changed_chunk_ranks_first_on_a_tie(tmp_path):
    # Equal code at one path gives equal search texts and equal vectors: a tie.
    unchanged = make_chunk("total = 1", has_changed_lines=False, start_line=1)
    changed = make_chunk("total = 1", has_changed_lines=True, start_line=9)

    selection = select_code_for_requirements(
        [make_requirement()],
        [unchanged, changed],
        make_embedders(),
        make_maker(FakeLLMClient(answer_with("A rule.")), tmp_path),
        chunks_per_requirement=2,
    )

    found = selection.found_chunks_by_requirement["REQ-001"]
    assert [result.pull_request_chunk for result in found] == [changed, unchanged]


def test_the_same_inputs_give_the_same_selection(tmp_path):
    chunks = [make_chunk(f"value_{number} = {number}", start_line=number) for number in range(1, 9)]
    requirements = [make_requirement("REQ-001"), make_requirement("REQ-002", text="Other.")]
    cache = InMemorySearchQueryCache()

    def run_selection() -> CodeSelection:
        return select_code_for_requirements(
            requirements,
            chunks,
            make_embedders(),
            make_maker(FakeLLMClient(answer_with("A rule.", ["value"])), tmp_path, cache),
            chunks_per_requirement=3,
        )

    assert run_selection() == run_selection()


def test_two_requirements_with_the_same_text_cost_one_call_and_one_query_vector(tmp_path):
    llm_client = FakeLLMClient(answer_with("A rule."))
    embedders = make_embedders()

    selection = select_code_for_requirements(
        [make_requirement("REQ-001", text="Same."), make_requirement("REQ-002", text="Same.")],
        [make_chunk("a = 1")],
        embedders,
        make_maker(llm_client, tmp_path),
        chunks_per_requirement=1,
    )

    assert llm_client.call_count == 1
    assert query_calls(embedders) == [["A rule."]]
    first, second = selection.found_chunks_by_requirement.values()
    assert first == second


def test_a_second_run_with_the_cache_makes_no_llm_call(tmp_path):
    cache = InMemorySearchQueryCache()
    requirements = [make_requirement()]
    chunks = [make_chunk("a = 1")]
    select_code_for_requirements(
        requirements,
        chunks,
        make_embedders(),
        make_maker(FakeLLMClient(answer_with("A rule.")), tmp_path, cache),
        1,
    )
    second_client = FakeLLMClient(answer_with("A rule."))

    select_code_for_requirements(
        requirements, chunks, make_embedders(), make_maker(second_client, tmp_path, cache), 1
    )

    assert second_client.call_count == 0


def test_a_failed_rewrite_call_is_a_code_search_error_and_embeds_nothing(tmp_path):
    llm_client = FakeLLMClient("", error=LLMProviderError("quota used up", 429))
    embedders = make_embedders()

    with pytest.raises(CodeSearchError, match="search query"):
        select_code_for_requirements(
            [make_requirement()],
            [make_chunk("a = 1")],
            embedders,
            make_maker(llm_client, tmp_path),
            20,
        )
    assert passage_calls(embedders) == []


class FailingEmbedder(FakeEmbedder):
    """Fails every call, as Cloudflare does when its daily allowance is used up."""

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        raise EmbeddingServiceError("Cloudflare: daily allowance used up (code 4006)\nmore")


def test_a_failed_code_embedder_is_one_code_search_error(tmp_path):
    embedders = SearchEmbedders(query_embedder=FakeEmbedder(), passage_embedder=FailingEmbedder())

    with pytest.raises(CodeSearchError) as raised:
        select_code_for_requirements(
            [make_requirement()],
            [make_chunk("a = 1")],
            embedders,
            make_maker(FakeLLMClient(answer_with("A rule.")), tmp_path),
            20,
        )

    message = str(raised.value)
    assert message.startswith("the PR's code could not be embedded (fake-embedding-model)")
    assert "code 4006" in message
    assert "\n" not in message


def test_a_failed_query_embedder_is_one_code_search_error(tmp_path):
    embedders = SearchEmbedders(query_embedder=FailingEmbedder(), passage_embedder=FakeEmbedder())

    with pytest.raises(CodeSearchError, match="search queries could not be embedded"):
        select_code_for_requirements(
            [make_requirement()],
            [make_chunk("a = 1")],
            embedders,
            make_maker(FakeLLMClient(answer_with("A rule.")), tmp_path),
            20,
        )


class ShortAnswerEmbedder(FakeEmbedder):
    """Returns one vector fewer than it was given texts: a broken answer."""

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return super().embed(texts)[:-1]


def test_a_broken_embedder_answer_is_a_code_search_error_too(tmp_path):
    embedders = SearchEmbedders(
        query_embedder=ShortAnswerEmbedder(), passage_embedder=FakeEmbedder()
    )

    with pytest.raises(CodeSearchError, match="BadVectorError") as raised:
        select_code_for_requirements(
            [make_requirement()],
            [make_chunk("a = 1")],
            embedders,
            make_maker(FakeLLMClient(answer_with("A rule.")), tmp_path),
            20,
        )

    assert raised.value.public_reason.endswith(
        ": the embedding service sent vectors that cannot be used"
    )


@pytest.mark.parametrize("chunks_per_requirement", [0, -1])
def test_k_below_one_is_refused(tmp_path, chunks_per_requirement):
    with pytest.raises(ValueError, match="chunks_per_requirement"):
        select_code_for_requirements(
            [make_requirement()],
            [make_chunk("a = 1")],
            make_embedders(),
            make_maker(FakeLLMClient(answer_with("A rule.")), tmp_path),
            chunks_per_requirement,
        )


# --- the record for the run history ---


def test_the_record_holds_hashes_places_and_scores_but_no_code(tmp_path):
    code = "def apply_discount(): return min(total, 50)"
    chunk = make_chunk(code, has_changed_lines=True, path="src/billing.py")
    selection = select_code_for_requirements(
        [make_requirement()],
        [chunk],
        make_embedders(),
        make_maker(FakeLLMClient(answer_with("A rule.")), tmp_path),
        1,
    )

    record = make_selection_record(selection)

    [chunk_record] = record["REQ-001"]
    assert chunk_record.chunk_hash == compute_sha256(
        b"src/billing.py :: top level\ndef apply_discount(): return min(total, 50)"
    )
    assert (chunk_record.path, chunk_record.start_line, chunk_record.end_line) == (
        "src/billing.py",
        1,
        1,
    )
    assert chunk_record.has_changed_lines
    assert "apply_discount" not in chunk_record.model_dump_json()


def test_the_chunk_hash_follows_the_search_text():
    same_code_other_file = make_chunk("a = 1", path="src/b.py")

    assert hash_chunk(make_chunk("a = 1")) == hash_chunk(make_chunk("a = 1"))
    assert hash_chunk(make_chunk("a = 1")) != hash_chunk(same_code_other_file)


def test_a_query_over_the_embedder_byte_limit_is_cut_and_still_searched(tmp_path, caplog):
    # A looping LLM answer is cached as it is; without the cut, every later run would fail on it.
    long_answer = answer_with("The discount is capped. " * 10, ["cap"])
    embedders = make_embedders()
    embedders.query_embedder.max_text_bytes = 60
    cache = InMemorySearchQueryCache()

    selection = select_code_for_requirements(
        [make_requirement()],
        [make_chunk("a = 1")],
        embedders,
        make_maker(FakeLLMClient(long_answer), tmp_path, cache),
        1,
    )

    [embedded_query] = query_calls(embedders)[0]
    assert embedded_query == "The discount is capped. The discount is capped. The discount"
    assert len(selection.found_chunks_by_requirement["REQ-001"]) == 1
    assert "A search query of 244 UTF-8 bytes is cut to the 60 bytes" in caplog.text
    assert "discount" not in caplog.text
