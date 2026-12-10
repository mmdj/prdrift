"""Tests for the miss-cost test of the retrieval gate: threshold, chunk choice and numbers."""

import random
from pathlib import Path
from typing import Any

import pytest

from experiments.miss_cost import (
    CHUNKS_SHOWN,
    RECALL_FLOOR,
    SOURCE_COMMIT,
    CallInput,
    CallResult,
    ChunkReference,
    DailyQuotaError,
    GateItem,
    add_diff_files,
    build_call_inputs,
    call_check,
    chunk_repository_at_commit,
    compute_language_numbers,
    compute_recall_threshold,
    find_implementing_chunk,
    format_chunks_as_diff,
    has_commit,
    make_answer_key,
    make_saved_result,
    pick_chunks,
    read_gate_items,
    read_saved_answers,
    save_answer,
)
from prdrift.application.accounting import JsonLinesLedger
from prdrift.application.check_pr import PROMPT_VERSION
from prdrift.application.llm_client import LLMAnswer, LLMProviderError
from prdrift.domain.code_chunks import CodeChunk
from prdrift.domain.diff import find_changed_line_ranges


def make_chunk(path: str, number: int) -> CodeChunk:
    """Return a small function chunk named after its number."""
    return CodeChunk(
        path=path,
        symbol_name=f"function_{number}",
        kind="function",
        start_line=number * 10 + 1,
        end_line=number * 10 + 2,
        text=f"def function_{number}():\n    return {number}",
    )


def make_result(
    language: str, run_name: str, status: str | None, item_id: str = "C01"
) -> CallResult:
    """Return a call result with a dummy input."""
    call_input = CallInput(item_id, language, run_name, "text", (), 0)  # type: ignore[arg-type]
    if status is None:
        return CallResult(call_input, error="LLMTimeoutError: slow")
    return CallResult(call_input, status=status)


@pytest.mark.parametrize(
    ("a_hit", "a_miss", "expected"),
    [
        (0.0, 1.0, 0.95),  # every miss is a false alarm: 1 - 0.05
        (0.1, 0.6, 0.9),  # 1 - 0.05 / 0.5 = 0.9 exactly, not rounded up to 0.95
        (0.0, 0.3, 0.85),  # 0.8333 rounded up
        (0.0, 0.11, RECALL_FLOOR),  # 0.545 is below the floor
        (0.2, 0.2, RECALL_FLOOR),  # a miss adds no false alarm
        (0.3, 0.1, RECALL_FLOOR),  # fewer false alarms on a miss: still the floor
    ],
)
def test_compute_recall_threshold(a_hit: float, a_miss: float, expected: float) -> None:
    assert compute_recall_threshold(a_hit, a_miss, 0.05) == expected


def test_pick_chunks_keeps_the_target_and_tops_up_a_small_file() -> None:
    own = [make_chunk("a.py", 1), make_chunk("a.py", 2)]
    other = [make_chunk("b.py", number) for number in range(10)]
    target = make_chunk("a.py", 0)

    chunks, topped_up_count = pick_chunks(own, other, [target], random.Random(1))

    assert len(chunks) == CHUNKS_SHOWN
    assert target in chunks
    assert set(own) <= set(chunks)
    assert topped_up_count == 2
    assert len(set(chunks)) == CHUNKS_SHOWN


def test_pick_chunks_is_the_same_for_the_same_seed() -> None:
    own = [make_chunk("a.py", number) for number in range(9)]

    first = pick_chunks(own, [], [], random.Random(7))
    second = pick_chunks(own, [], [], random.Random(7))

    assert first == second
    assert first[1] == 0


def test_format_chunks_as_diff_keeps_path_and_line_range() -> None:
    chunk = make_chunk("src/a.py", 3)

    diff = format_chunks_as_diff((chunk,))

    assert "+++ b/src/a.py" in diff
    assert "+def function_3():" in diff
    assert find_changed_line_ranges(diff) == ((31, 32),)


def test_find_implementing_chunk_refuses_a_missing_symbol() -> None:
    reference = ChunkReference("a.py", "no_such_function")

    with pytest.raises(ValueError, match="0 chunks named no_such_function"):
        find_implementing_chunk([make_chunk("a.py", 1)], "C99", reference)


def test_find_implementing_chunk_picks_a_piece_by_its_text() -> None:
    first_piece = make_chunk("a.py", 1)
    second_piece = first_piece.model_copy(update={"text": "    return refuse(body)"})
    reference = ChunkReference("a.py", "function_1", contains="refuse(")

    assert find_implementing_chunk([first_piece, second_piece], "M99", reference) == second_piece
    with pytest.raises(ValueError, match="2 chunks named function_1"):
        find_implementing_chunk(
            [first_piece, second_piece], "M99", ChunkReference("a.py", "function_1")
        )


def test_miss_run_never_shows_the_implementing_chunk() -> None:
    items = [
        GateItem(
            "C01",
            False,
            "src/a.py",
            (ChunkReference("src/a.py", "function_0"),),
            {"en": "x", "he": "y"},
        )
    ]
    chunks_by_path = {
        "src/a.py": [make_chunk("src/a.py", number) for number in range(3)],
        "src/b.py": [make_chunk("src/b.py", number) for number in range(10)],
    }

    call_inputs = build_call_inputs(items, chunks_by_path, seed=1)

    target = chunks_by_path["src/a.py"][0]
    by_key = {(call.language, call.run_name): call for call in call_inputs}
    assert target in by_key[("en", "hit")].chunks
    assert target not in by_key[("en", "miss")].chunks
    # Both languages see the same chunks.
    assert by_key[("en", "miss")].chunks == by_key[("he", "miss")].chunks


def test_language_numbers_drop_an_item_with_a_failed_call() -> None:
    results = [
        make_result("en", "hit", "DONE"),
        make_result("en", "miss", "MISSING"),
        make_result("en", "hit", "DONE", item_id="C02"),
        make_result("en", "miss", None, item_id="C02"),
        make_result("en", "negative", "MISSING", item_id="N01"),
        make_result("en", "negative", "DONE", item_id="N02"),
    ]

    numbers = compute_language_numbers(results, "en", 0.05)

    assert numbers.hit_count == 1
    assert numbers.a_hit == 0.0
    assert numbers.a_miss == 1.0
    assert numbers.d_neg == 0.5
    assert numbers.r_min == 0.95
    assert numbers.negative_statuses == {"DONE": 1, "MISSING": 1}


def test_pairs_file_matches_the_code() -> None:
    """Every positive names exactly one chunk of the fixed commit, and every home file has chunks."""
    if not has_commit(SOURCE_COMMIT):
        pytest.skip(f"commit {SOURCE_COMMIT} is not in this clone (shallow checkout)")
    items = read_gate_items()
    chunks_by_path = add_diff_files(chunk_repository_at_commit(SOURCE_COMMIT), items)

    call_inputs = build_call_inputs(items, chunks_by_path, seed=49)

    positives = [item for item in items if not item.is_negative]
    negatives = [item for item in items if item.is_negative]
    assert len(positives) >= 20
    assert len(negatives) >= 10
    assert len([item for item in positives if not item.is_multi_chunk]) >= 20
    assert len(call_inputs) == 2 * (2 * len(positives) + len(negatives))


def test_partial_run_shows_one_part_and_the_full_run_all_parts() -> None:
    parts = (ChunkReference("src/a.py", "function_0"), ChunkReference("src/b.py", "function_0"))
    items = [GateItem("M01", False, "src/a.py", parts, {"en": "x", "he": "y"})]
    chunks_by_path = {
        "src/a.py": [make_chunk("src/a.py", number) for number in range(6)],
        "src/b.py": [make_chunk("src/b.py", number) for number in range(6)],
        "src/c.py": [make_chunk("src/c.py", number) for number in range(6)],
    }

    call_inputs = build_call_inputs(items, chunks_by_path, seed=3)

    implementing = {chunks_by_path["src/a.py"][0], chunks_by_path["src/b.py"][0]}
    by_key = {(call.language, call.run_name): call for call in call_inputs}
    assert implementing <= set(by_key[("en", "multi_hit")].chunks)
    assert len(implementing & set(by_key[("en", "partial")].chunks)) == 1
    assert {"hit", "miss"}.isdisjoint(run_name for _, run_name in by_key)


def test_saved_answer_is_read_back_under_the_same_key(tmp_path: Path) -> None:
    call_input = CallInput("C01", "he", "miss", "text", (make_chunk("a.py", 1),), 0)
    key = make_answer_key(call_input, "cloudflare/model", "v4")
    answers_path = tmp_path / "answers.jsonl"

    save_answer(answers_path, key, CallResult(call_input, status="DONE", reason="r | s"))
    saved_result = make_saved_result(call_input, read_saved_answers(answers_path)[key])

    assert saved_result.status == "DONE"
    assert saved_result.reason == "r | s"
    assert not saved_result.is_gate_changed


def test_answer_key_changes_with_the_text_the_code_and_the_model() -> None:
    call_input = CallInput("C01", "he", "miss", "text", (make_chunk("a.py", 1),), 0)
    key = make_answer_key(call_input, "cloudflare/model", "v4")

    other_text = CallInput("C01", "he", "miss", "other", call_input.chunks, 0)
    other_code = CallInput("C01", "he", "miss", "text", (make_chunk("a.py", 2),), 0)
    assert make_answer_key(other_text, "cloudflare/model", "v4") != key
    assert make_answer_key(other_code, "cloudflare/model", "v4") != key
    assert make_answer_key(call_input, "groq/model", "v4") != key
    assert make_answer_key(call_input, "cloudflare/model", "v5") != key


class QuotaUsedUpClient:
    """A model client whose provider says the free daily quota is used up."""

    provider = "cloudflare"
    model = "model"

    def ask_for_json(self, prompt: str, json_schema: dict[str, Any]) -> LLMAnswer:
        raise LLMProviderError(
            "cloudflare/model: AiError: you have used up your daily free allocation", 429
        )


def test_daily_quota_stops_the_run_with_no_retry(tmp_path: Path) -> None:
    call_input = CallInput("C01", "en", "hit", "text", (make_chunk("src/a.py", 1),), 0)
    ledger = JsonLinesLedger(tmp_path / "ledger.jsonl")

    with pytest.raises(DailyQuotaError, match="daily free allocation"):
        call_check(QuotaUsedUpClient(), call_input, PROMPT_VERSION, ledger)


def test_no_answers_file_means_no_saved_answers(tmp_path: Path) -> None:
    assert read_saved_answers(tmp_path / "missing.jsonl") == {}


def test_a_cut_answer_line_is_skipped_and_the_whole_ones_are_kept(tmp_path: Path) -> None:
    call_input = CallInput("C01", "he", "miss", "text", (make_chunk("a.py", 1),), 0)
    key = make_answer_key(call_input, "cloudflare/model", "v4")
    answers_path = tmp_path / "answers.jsonl"
    save_answer(answers_path, key, CallResult(call_input, status="DONE", reason="r"))
    with answers_path.open("a", encoding="utf-8") as answers_file:
        answers_file.write('{"key": "cut", "sta')

    assert list(read_saved_answers(answers_path)) == [key]


def test_multi_chunk_numbers_stay_out_of_the_threshold() -> None:
    results = [
        make_result("en", "hit", "DONE"),
        make_result("en", "miss", "MISSING"),
        make_result("en", "multi_hit", "DONE", item_id="M01"),
        make_result("en", "partial", "MISSING", item_id="M01"),
        make_result("en", "multi_hit", "MISSING", item_id="M02"),
        make_result("en", "partial", "DONE", item_id="M02"),
    ]

    numbers = compute_language_numbers(results, "en", 0.05)

    assert numbers.a_hit == 0.0
    assert numbers.r_min == 0.95
    assert numbers.a_multi_hit == 0.5
    assert numbers.a_partial == 0.5
    assert numbers.partial_count == 2
