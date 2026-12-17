"""Tests for the miss-cost test of the retrieval gate: threshold, chunk choice and numbers."""

import argparse
import json
import random
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from experiments.miss_cost import (
    CHUNKS_SHOWN,
    DEFAULT_SEED,
    PAIRS_PATH,
    RECALL_FLOOR,
    SOURCE_COMMIT,
    CallInput,
    CallResult,
    ChunkReference,
    DailyQuotaError,
    GateItem,
    SearchRanking,
    build_call_inputs,
    build_ranked_call_inputs,
    call_check,
    check_chunk_count,
    chunk_item_codebases,
    compute_language_numbers,
    compute_recall_threshold,
    describe_pairs_path,
    find_implementing_chunk,
    find_item_with_too_many_parts,
    format_chunks_as_diff,
    has_commit,
    hash_pairs_file,
    main,
    make_answer_key,
    make_run_settings,
    make_saved_result,
    name_chunk,
    pick_chunks,
    read_gate_items,
    read_saved_answers,
    read_search_ranking,
    save_answer,
)
from prdrift.application.accounting import JsonLinesLedger
from prdrift.application.check_pr import PROMPT_VERSION
from prdrift.application.llm_client import LLMAnswer, LLMProviderError
from prdrift.domain.code_chunks import CodeChunk
from prdrift.domain.diff import find_changed_line_ranges
from prdrift.domain.snapshot import compute_sha256

HELDOUT_B_PATH = Path("experiments/data/heldout_b_slova_pairs.json")
# SHA-256 of the 132 answer keys of the dev pairs as the gate run of 2026-12 saved them (model
# cloudflare/@cf/openai/gpt-oss-120b, check_pr prompt v4, seed 49, code of SOURCE_COMMIT).
DEV_ANSWER_KEYS_SHA256 = "5eb111a5f570eff5a1278e51a4b1ba5fdf71e7315a5b57eb26503dafe058f663"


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


def test_pick_chunks_shows_the_asked_number_of_chunks() -> None:
    own = [make_chunk("a.py", number) for number in range(1, 4)]
    other = [make_chunk("b.py", number) for number in range(30)]
    target = make_chunk("a.py", 0)

    chunks, topped_up_count = pick_chunks(own, other, [target], random.Random(1), chunks_shown=20)

    assert len(chunks) == len(set(chunks)) == 20
    assert target in chunks
    assert topped_up_count == 16


def test_pick_chunks_refuses_more_chunks_than_the_codebase_has() -> None:
    own = [make_chunk("a.py", number) for number in range(3)]

    with pytest.raises(ValueError, match="only 3 to choose from"):
        pick_chunks(own, [], [], random.Random(1), chunks_shown=20)


def test_pick_chunks_refuses_fewer_places_than_chunks_that_must_be_shown() -> None:
    parts = [make_chunk("a.py", number) for number in range(3)]

    with pytest.raises(ValueError, match="3 chunks must be shown, but a call shows 2"):
        pick_chunks([], [], parts, random.Random(1), chunks_shown=2)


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

    call_inputs = build_call_inputs(items, {"one": chunks_by_path}, {"C01": "one"}, seed=1)

    target = chunks_by_path["src/a.py"][0]
    by_key = {(call.language, call.run_name): call for call in call_inputs}
    assert target in by_key[("en", "hit")].chunks
    assert target not in by_key[("en", "miss")].chunks
    # Both languages see the same chunks.
    assert by_key[("en", "miss")].chunks == by_key[("he", "miss")].chunks


def test_every_run_shows_the_asked_number_of_chunks_and_a_miss_stays_a_miss() -> None:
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
        "src/b.py": [make_chunk("src/b.py", number) for number in range(30)],
    }

    call_inputs = build_call_inputs(
        items, {"one": chunks_by_path}, {"C01": "one"}, seed=1, chunks_shown=20
    )

    target = chunks_by_path["src/a.py"][0]
    assert {len(call.chunks) for call in call_inputs} == {20}
    assert all(target not in call.chunks for call in call_inputs if call.run_name == "miss")
    assert all(target in call.chunks for call in call_inputs if call.run_name == "hit")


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
    chunks_by_codebase, codebase_by_item = chunk_item_codebases(items, PAIRS_PATH)

    call_inputs = build_call_inputs(items, chunks_by_codebase, codebase_by_item, seed=49)

    assert list(chunks_by_codebase) == [f"prdrift@{SOURCE_COMMIT}"]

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

    call_inputs = build_call_inputs(items, {"one": chunks_by_path}, {"M01": "one"}, seed=3)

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


def make_window(path: str, text: str, number: int) -> CodeChunk:
    """Return a window chunk (no symbol), as the chunker cuts a file it cannot parse."""
    return CodeChunk(
        path=path,
        symbol_name=None,
        kind="window",
        start_line=number * 10 + 1,
        end_line=number * 10 + 10,
        text=text,
    )


def test_no_half_of_a_split_function_reaches_the_miss_run() -> None:
    """Two codebases; the item's part is split over two windows, and its file has few chunks."""
    first_half = make_window("page.html", "start of draw\nfirst half only", 0)
    second_half = make_window("page.html", "second half only\nend of draw", 1)
    own_codebase = {
        "page.html": [first_half, second_half, make_window("page.html", "unrelated", 2)],
        "lib/helpers.py": [make_chunk("lib/helpers.py", number) for number in range(10)],
    }
    other_codebase = {
        "src/other.py": [make_chunk("src/other.py", number) for number in range(10)],
    }
    item = GateItem(
        "S1",
        False,
        "page.html",
        (ChunkReference("page.html", None, "first half only", ("second half only",)),),
        {"en": "draw", "he": "draw"},
    )

    for seed in range(20):
        call_inputs = build_call_inputs(
            [item], {"own@1": own_codebase, "other@1": other_codebase}, {"S1": "own@1"}, seed
        )

        by_key = {(call.language, call.run_name): call for call in call_inputs}
        miss_chunks = by_key[("en", "miss")].chunks
        assert first_half not in miss_chunks
        assert second_half not in miss_chunks
        assert first_half in by_key[("en", "hit")].chunks
        # The file has one free chunk, so the miss run is topped up from the same codebase,
        # whose other file does not start with src/; the other codebase never shows up.
        assert by_key[("en", "miss")].topped_up_count == 4
        shown_paths = {chunk.path for call in call_inputs for chunk in call.chunks}
        assert "src/other.py" not in shown_paths


def test_top_up_never_takes_the_diff_file_of_another_item() -> None:
    chunks_by_path = {
        "src/a.py": [make_chunk("src/a.py", 0)],
        "src/b.py": [make_chunk("src/b.py", number) for number in range(6)],
        "pricing.py": [make_chunk("pricing.py", number) for number in range(6)],
    }
    items = [
        GateItem(
            "C01",
            False,
            "src/a.py",
            (ChunkReference("src/a.py", "function_0"),),
            {"en": "x", "he": "y"},
        ),
        GateItem("N01", True, "pricing.py", (), {"en": "x", "he": "y"}, from_diff="cases/c.diff"),
    ]

    call_inputs = build_call_inputs(
        items, {"one": chunks_by_path}, {"C01": "one", "N01": "one"}, seed=5
    )

    c01_paths = {
        chunk.path for call in call_inputs if call.item_id == "C01" for chunk in call.chunks
    }
    assert "pricing.py" not in c01_paths


def write_held_out_pairs(tmp_path: Path) -> Path:
    """Write a frozen copy of one file and a pairs file with one positive and one negative."""
    folder = tmp_path / "copy"
    (folder / "pkg").mkdir(parents=True)
    functions = "\n\n".join(f"def step_{number}():\n    return {number}" for number in range(6))
    (folder / "pkg" / "core.py").write_text(functions + "\n", encoding="utf-8")
    hashes = {"pkg/core.py": compute_sha256((folder / "pkg" / "core.py").read_bytes())}
    pairs = {
        # An absolute folder: pathlib keeps it whole when it is joined to the repo root.
        "repositories": {"local/demo": {"local_folder": folder.as_posix(), "files": hashes}},
        "items": [
            {
                "id": "B01",
                "repository": "local/demo",
                "commit": "frozen-1",
                "path": "pkg/core.py",
                "symbol": "step_2",
                "en": "x",
                "he": "y",
            },
            {
                "id": "B02",
                "repository": "local/demo",
                "commit": "frozen-1",
                "negative": True,
                "path": "pkg/core.py",
                "en": "x",
                "he": "y",
            },
        ],
    }
    pairs_path = tmp_path / "pairs.json"
    pairs_path.write_text(json.dumps(pairs), encoding="utf-8")
    return pairs_path


def test_a_held_out_pairs_file_builds_inputs_from_its_frozen_copy(tmp_path: Path) -> None:
    pairs_path = write_held_out_pairs(tmp_path)
    items = read_gate_items(pairs_path)

    chunks_by_codebase, codebase_by_item = chunk_item_codebases(items, pairs_path)
    call_inputs = build_call_inputs(items, chunks_by_codebase, codebase_by_item, seed=49)

    assert codebase_by_item == {"B01": "local/demo@frozen-1", "B02": "local/demo@frozen-1"}
    assert sorted({call.run_name for call in call_inputs}) == ["hit", "miss", "negative"]
    assert all(chunk.path == "pkg/core.py" for call in call_inputs for chunk in call.chunks)


@pytest.mark.skipif(
    not Path("data/heldout_b/slova").is_dir(), reason="the frozen copy of set (b) is git-ignored"
)
def test_held_out_set_b_builds_its_inputs() -> None:
    items = read_gate_items(HELDOUT_B_PATH)

    chunks_by_codebase, codebase_by_item = chunk_item_codebases(items, HELDOUT_B_PATH)
    call_inputs = build_call_inputs(items, chunks_by_codebase, codebase_by_item, seed=49)

    positives = [item for item in items if not item.is_negative]
    negatives = [item for item in items if item.is_negative]
    assert len(call_inputs) == 2 * (2 * len(positives) + len(negatives))


def test_dev_pairs_still_show_what_the_saved_answers_were_given() -> None:
    """A change to the chunk choice would void every saved answer of the dev-pairs gate run."""
    if not has_commit(SOURCE_COMMIT):
        pytest.skip(f"commit {SOURCE_COMMIT} is not in this clone (shallow checkout)")
    items = read_gate_items()
    chunks_by_codebase, codebase_by_item = chunk_item_codebases(items, PAIRS_PATH)

    call_inputs = build_call_inputs(items, chunks_by_codebase, codebase_by_item, DEFAULT_SEED)

    keys = [
        make_answer_key(call_input, "cloudflare/@cf/openai/gpt-oss-120b", "v4")
        for call_input in call_inputs
    ]
    assert len(keys) == 132
    assert compute_sha256("\n".join(keys).encode("utf-8")) == DEV_ANSWER_KEYS_SHA256


def test_a_pairs_file_outside_the_repo_is_named_as_given(tmp_path: Path) -> None:
    outside_path = tmp_path / "pairs.json"

    assert describe_pairs_path(outside_path) == outside_path.as_posix()
    assert describe_pairs_path(PAIRS_PATH) == "experiments/data/code_retrieval_pairs.json"


def make_item_with_parts(item_id: str, part_count: int) -> GateItem:
    """Return a positive requirement with this many parts in one file."""
    parts = tuple(ChunkReference("src/a.py", f"function_{number}") for number in range(part_count))
    return GateItem(item_id, False, "src/a.py", parts, {"en": "x", "he": "y"})


def test_a_chunk_count_below_the_largest_part_count_is_found_before_any_code_is_cut() -> None:
    items = [make_item_with_parts("C01", 1), make_item_with_parts("M01", 3)]

    assert find_item_with_too_many_parts(items, 2) == items[1]
    assert find_item_with_too_many_parts(items, 3) is None
    assert find_item_with_too_many_parts([], 1) is None


@pytest.mark.parametrize(("value", "expected"), [("1", 1), ("20", 20)])
def test_check_chunk_count_takes_a_whole_number_of_at_least_one(value: str, expected: int) -> None:
    assert check_chunk_count(value) == expected


@pytest.mark.parametrize("value", ["0", "-3"])
def test_check_chunk_count_refuses_zero_and_negative(value: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError, match="at least 1"):
        check_chunk_count(value)


def test_report_settings_name_the_chunks_shown_per_call() -> None:
    arguments = argparse.Namespace(prompt_version="v4", seed=49, chunks_shown=20, pairs=PAIRS_PATH)
    chunks_by_codebase = {"one": {"src/a.py": [make_chunk("src/a.py", 0)]}}

    settings = make_run_settings(
        arguments,
        "cloudflare / gpt-oss-120b",
        chunks_by_codebase,
        datetime(2026, 12, 13, tzinfo=UTC),
    )

    assert settings["chunks shown per call"] == "20"
    assert settings["date"] == "2026-12-13 00:00 UTC"


def run_dry(monkeypatch: pytest.MonkeyPatch, pairs_path: Path, chunks_shown: int) -> None:
    """Run the command line as a dry run with this many chunks per call."""
    # The source commit is not read for held-out pairs, but the command line checks that it exists.
    arguments = ["--dry-run", "--pairs", str(pairs_path), "--source-commit", "HEAD"]
    monkeypatch.setattr(
        sys, "argv", ["miss_cost.py", *arguments, "--chunks-shown", str(chunks_shown)]
    )
    main()


def test_the_command_line_shows_the_asked_number_of_chunks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_dry(monkeypatch, write_held_out_pairs(tmp_path), chunks_shown=3)

    call_lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("B0")]
    assert len(call_lines) == 6
    assert all(line.count("core.py:") == 3 for line in call_lines)


def test_the_command_line_refuses_fewer_chunks_than_a_requirement_has_parts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(SystemExit, match="--chunks-shown 1 is below the 3 parts"):
        run_dry(monkeypatch, HELDOUT_B_PATH, chunks_shown=1)


def build_ranked(
    item: GateItem, code: list[CodeChunk], ranked: list[CodeChunk], chunks_shown: int
) -> tuple[list[CallInput], list[str]]:
    """Return the calls of one item whose search gave the same ranking in both languages."""
    names = [name_chunk(chunk) for chunk in ranked]
    ranking = SearchRanking("model", 50, {item.item_id: {"en": names, "he": names}})
    chunks_by_path: dict[str, list[CodeChunk]] = {}
    for chunk in code:
        chunks_by_path.setdefault(chunk.path, []).append(chunk)
    return build_ranked_call_inputs(
        [item],
        {"code": chunks_by_path},
        {item.item_id: "code"},
        ranking,
        DEFAULT_SEED,
        chunks_shown,
    )


def make_ranked_item(part_numbers: list[int]) -> GateItem:
    """Return a requirement implemented by the numbered functions of a.py; none = a negative."""
    parts = tuple(ChunkReference("a.py", f"function_{number}") for number in part_numbers)
    return GateItem("C01", not parts, "a.py", parts, {"en": "text", "he": "text"})


def test_a_ranked_call_shows_exactly_the_top_chunks_of_the_search() -> None:
    code = [make_chunk("a.py", number) for number in range(10)]
    ranked = [code[7], code[2], code[5], code[1]]

    call_inputs, search_misses = build_ranked(make_ranked_item([2]), code, ranked, 3)

    assert [call_input.run_name for call_input in call_inputs] == ["hit", "hit"]
    assert all(set(call_input.chunks) == set(ranked[:3]) for call_input in call_inputs)
    assert search_misses == []


def test_a_requirement_below_the_top_is_a_search_miss_and_not_a_call() -> None:
    code = [make_chunk("a.py", number) for number in range(10)]

    call_inputs, search_misses = build_ranked(make_ranked_item([1]), code, code[3:7] + [code[1]], 4)

    assert call_inputs == []
    assert search_misses == ["C01 en", "C01 he"]


@pytest.mark.parametrize(
    ("part_numbers", "expected"), [([1, 2], "multi_hit"), ([1, 9], "partial"), ([], "negative")]
)
def test_the_run_name_says_how_much_of_the_requirement_was_found(
    part_numbers: list[int], expected: str
) -> None:
    code = [make_chunk("a.py", number) for number in range(10)]

    call_inputs, _ = build_ranked(make_ranked_item(part_numbers), code, code[:4], 4)

    assert {call_input.run_name for call_input in call_inputs} == {expected}


def test_the_other_half_of_a_split_function_counts_as_found_by_the_search() -> None:
    halves = [
        CodeChunk(
            path="a.py", symbol_name=None, kind="window", start_line=line, end_line=line, text=text
        )
        for line, text in ((1, "first half"), (2, "other half"))
    ]
    part = ChunkReference("a.py", None, "first half", ("other half",))
    item = GateItem("C01", False, "a.py", (part,), {"en": "text", "he": "text"})

    call_inputs, search_misses = build_ranked(item, halves, [halves[1]], 1)

    assert [call_input.run_name for call_input in call_inputs] == ["hit", "hit"]
    assert search_misses == []


def test_ranked_chunks_are_shown_in_a_shuffled_order_that_repeats() -> None:
    """The place in the prompt must not tell the model which chunk the search liked best."""
    code = [make_chunk("a.py", number) for number in range(20)]

    first_run, _ = build_ranked(make_ranked_item([0]), code, code, 20)
    second_run, _ = build_ranked(make_ranked_item([0]), code, code, 20)

    assert list(first_run[0].chunks) != code
    assert first_run == second_run


def test_a_codebase_smaller_than_the_chunk_count_is_shown_whole() -> None:
    code = [make_chunk("a.py", number) for number in range(3)]

    call_inputs, _ = build_ranked(make_ranked_item([0]), code, code, 20)

    assert set(call_inputs[0].chunks) == set(code)


def test_a_ranking_of_other_code_is_refused() -> None:
    code = [make_chunk("a.py", number) for number in range(3)]

    with pytest.raises(ValueError, match="not in this codebase"):
        build_ranked(make_ranked_item([0]), code, [make_chunk("gone.py", 0)], 3)


def test_multi_chunk_requirements_are_asked_last() -> None:
    code = [make_chunk("a.py", number) for number in range(4)]
    names = [name_chunk(chunk) for chunk in code]
    multi = make_ranked_item([0, 1])
    single = GateItem("C02", False, "a.py", (ChunkReference("a.py", "function_2"),), multi.texts)
    ranking = SearchRanking(
        "model", 50, {key: {"en": names, "he": names} for key in ("C01", "C02")}
    )

    call_inputs, _ = build_ranked_call_inputs(
        [multi, single], {"code": {"a.py": code}}, {"C01": "code", "C02": "code"}, ranking, 1, 4
    )

    assert [call_input.item_id for call_input in call_inputs] == ["C02", "C02", "C01", "C01"]


def test_a_ranking_file_is_read_back_only_for_its_own_pairs(tmp_path: Path) -> None:
    pairs_path = tmp_path / "pairs.json"
    pairs_path.write_text("{}", encoding="utf-8")
    ranking_path = tmp_path / "ranking.json"
    stored = {
        "model": "model",
        "pairs_sha256": hash_pairs_file(pairs_path),
        "depth": 50,
        "rankings": {"C01": {"en": [["a.py", None, "hash"]]}},
    }
    ranking_path.write_text(json.dumps(stored), encoding="utf-8")

    ranking = read_search_ranking(ranking_path, pairs_path)

    assert ranking.rankings == {"C01": {"en": [("a.py", None, "hash")]}}
    pairs_path.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="was not made for"):
        read_search_ranking(ranking_path, pairs_path)
