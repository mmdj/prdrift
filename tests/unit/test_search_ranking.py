"""Tests for the saved search rankings the miss-cost judge reads: what is ranked and the file."""

import functools
import json
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from experiments import miss_cost, search_ranking
from experiments.code_retrieval import ModelSource
from experiments.miss_cost import (
    CallInput,
    CallResult,
    ChunkReference,
    build_ranked_call_inputs,
    read_search_ranking,
)
from experiments.query_rewrite import QueryRewrite, RewriteResults
from experiments.retrieval_models import QWEN3_EMBEDDING_MODEL
from experiments.search_ranking import RANKING_DEPTH, make_ranking_file, rank_items
from tests.fakes import FakeLLMClient
from tests.unit.test_code_retrieval import (
    KeywordEmbedder,
    make_chunk,
    make_item,
    make_pool,
)
from tests.unit.test_miss_cost import write_held_out_pairs


def make_source(embedder: KeywordEmbedder) -> ModelSource:
    """Return a local model source whose both roles are one fake embedder."""
    return ModelSource("keyword-model", "rev", embedder, embedder, is_remote=False)


def make_rewrites(keywords_by_text: dict[str, list[str]]) -> RewriteResults:
    """Return a saved rewrite per text: the same words in English, with these code keywords."""
    return RewriteResults(
        rewrites={
            text: QueryRewrite(english_text=f"english {text}", keywords=keywords)
            for text, keywords in keywords_by_text.items()
        }
    )


def test_every_requirement_is_ranked_in_both_languages_negatives_too(tmp_path: Path) -> None:
    pool = make_pool(["def alpha(): pass", "def beta(): pass"], {"C01": [1]})
    items = [
        make_item("C01", [ChunkReference("src/file1.py", "symbol1")], texts={"en": "a", "he": "b"}),
        make_item("N01", [], is_negative=True, texts={"en": "c", "he": "d"}),
    ]
    rewrites = make_rewrites({"a": ["beta"], "b": ["beta"], "c": ["alpha"], "d": ["alpha"]})

    rankings = rank_items(
        make_source(KeywordEmbedder(["alpha", "beta"])), items, pool, rewrites, tmp_path
    )

    assert rankings == {"C01": {"en": [1, 0], "he": [1, 0]}, "N01": {"en": [0, 1], "he": [0, 1]}}


def test_the_search_uses_the_header_format_and_keyword_queries(tmp_path: Path) -> None:
    pool = make_pool(["def alpha(): pass"], {"C01": [0]})
    items = [make_item("C01", [ChunkReference("src/file0.py", "symbol0")])]
    texts = items[0].texts
    embedder = KeywordEmbedder(["alpha"])

    rank_items(
        make_source(embedder),
        items,
        pool,
        make_rewrites({texts["en"]: ["alpha", "beta"], texts["he"]: ["gamma"]}),
        tmp_path,
    )

    assert embedder.calls == [
        ["src/file0.py :: symbol0\ndef alpha(): pass"],
        # English is searched as written, the Hebrew text by its translation.
        [f"{texts['en']}\nalpha beta"],
        [f"english {texts['he']}\ngamma"],
    ]


def test_a_requirement_without_a_query_stops_the_run_and_is_named(tmp_path: Path) -> None:
    pool = make_pool(["def alpha(): pass"], {"C01": [0]})
    items = [make_item("C01", [ChunkReference("src/file0.py", "symbol0")])]
    rewrites = RewriteResults(failures={items[0].texts["en"]: "LLMProviderError: down"})

    with pytest.raises(SystemExit, match="no en query for: .*C01.*LLMProviderError: down"):
        rank_items(make_source(KeywordEmbedder(["alpha"])), items, pool, rewrites, tmp_path)


def test_a_ranking_keeps_only_the_nearest_chunks(tmp_path: Path) -> None:
    texts = [f"def other_{number}(): pass" for number in range(RANKING_DEPTH)]
    pool = make_pool([*texts, "def alpha(): pass"], {"C01": [RANKING_DEPTH]})
    items = [make_item("C01", [ChunkReference("src/file50.py", "symbol50")])]
    rewrites = make_rewrites({text: ["alpha"] for text in items[0].texts.values()})

    rankings = rank_items(make_source(KeywordEmbedder(["alpha"])), items, pool, rewrites, tmp_path)

    assert len(rankings["C01"]["en"]) == RANKING_DEPTH
    assert rankings["C01"]["en"][0] == RANKING_DEPTH


def test_the_judge_finds_the_chunks_a_saved_ranking_names(tmp_path: Path) -> None:
    pairs_path = tmp_path / "pairs.json"
    pairs_path.write_text("{}", encoding="utf-8")
    pool = make_pool(["def alpha(): pass", "def beta(): pass"], {"C01": [1]})
    item = make_item("C01", [ChunkReference("src/file1.py", "symbol1")])
    content = make_ranking_file({"C01": {"en": [1, 0], "he": [0, 1]}}, pool, "model", pairs_path)
    ranking_path = tmp_path / "ranking.json"
    ranking_path.write_text(json.dumps(content), encoding="utf-8")
    code = {
        path: [make_chunk(path, symbol, text)]
        for path, symbol, text in zip(pool.paths, pool.symbols, pool.texts, strict=True)
    }

    call_inputs, search_misses = build_ranked_call_inputs(
        [item],
        {"code": code},
        {"C01": "code"},
        read_search_ranking(ranking_path, pairs_path),
        seed=49,
        chunks_shown=1,
    )

    # English found the right chunk first; Hebrew put another one above it.
    assert [(call.language, call.chunks) for call in call_inputs] == [
        ("en", tuple(code["src/file1.py"]))
    ]
    assert search_misses == ["C01 he"]


def save_ranking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pairs_path: Path, hebrew_keyword: str
) -> Path:
    """Run search_ranking.py with fakes; English finds step_2 first, Hebrew the given keyword."""
    source = make_source(KeywordEmbedder(["step_2", "step_4"]))

    def rewrite_without_llm(_texts: Sequence[str], *_arguments: object) -> RewriteResults:
        return make_rewrites({"x": ["step_2"], "y": [hebrew_keyword]})

    monkeypatch.setattr(search_ranking, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(
        search_ranking, "rank_items", functools.partial(rank_items, cache_dir=tmp_path)
    )
    monkeypatch.setattr(search_ranking, "make_rewrite_client", lambda *_a, **_k: (None, None))
    monkeypatch.setattr(search_ranking, "rewrite_queries", rewrite_without_llm)
    monkeypatch.setattr(search_ranking, "open_model_by_name", lambda _name: source)
    # PyTorch is in the optional group, and the fake model needs no seed.
    monkeypatch.setattr(search_ranking, "seed_torch", lambda: None)
    monkeypatch.setattr(sys, "argv", ["search_ranking.py", "--pairs", str(pairs_path)])
    search_ranking.main()
    return search_ranking.make_ranking_path(QWEN3_EMBEDDING_MODEL, pairs_path)


def run_judge(monkeypatch: pytest.MonkeyPatch, pairs_path: Path, arguments: Sequence[str]) -> None:
    """Run the command line of miss_cost.py on a held-out pairs file."""
    common = ["miss_cost.py", "--pairs", str(pairs_path), "--source-commit", "HEAD"]
    monkeypatch.setattr(sys, "argv", [*common, *arguments])
    miss_cost.main()


def test_the_command_lines_save_a_ranking_and_show_it_to_the_judge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pairs_path = write_held_out_pairs(tmp_path)
    ranking_path = save_ranking(tmp_path, monkeypatch, pairs_path, hebrew_keyword="step_2")

    run_judge(
        monkeypatch,
        pairs_path,
        ["--dry-run", "--chunks-shown", "1", "--ranking", str(ranking_path)],
    )

    output = capsys.readouterr().out
    # Only step_2, the nearest chunk: the positive is found, the negative is shown the same code.
    assert "4 calls: {'hit': 2, 'negative': 2}" in output
    assert "B01 en hit: core.py:7-8" in output
    assert "search misses, not asked: none" in output


def test_the_report_names_the_search_misses_and_the_model_is_not_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pairs_path = write_held_out_pairs(tmp_path)
    ranking_path = save_ranking(tmp_path, monkeypatch, pairs_path, hebrew_keyword="step_4")
    asked: list[str] = []

    def answer(_client: object, call_input: CallInput, *_arguments: object) -> CallResult:
        asked.append(" ".join(miss_cost.describe_call(call_input)))
        return CallResult(call_input, status="DONE")

    monkeypatch.setattr(miss_cost, "has_commit", lambda _commit: True)
    monkeypatch.setattr(miss_cost, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(miss_cost, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(miss_cost, "ANSWERS_PATH", tmp_path / "answers.jsonl")
    monkeypatch.setattr(miss_cost, "make_llm_client", lambda _provider: FakeLLMClient(""))
    monkeypatch.setattr(miss_cost, "call_check", answer)

    thresholds = ["--allowed-false-alarms", "0.05", "--required-gap-share", "0.9"]
    run_judge(
        monkeypatch,
        pairs_path,
        ["--chunks-shown", "1", "--ranking", str(ranking_path), *thresholds],
    )

    assert asked == ["B01 en hit", "B02 en negative", "B02 he negative"]
    (report_path,) = tmp_path.glob("miss_cost_*.md")
    report = report_path.read_text(encoding="utf-8")
    assert "- search misses, not asked: B01 he\n" in report
    assert f"({ranking_path.name})" in report


@pytest.mark.parametrize(
    ("content", "reason"),
    [("not json", "Expecting value"), ("[]", "list indices"), ("{}", "pairs_sha256")],
)
def test_a_broken_ranking_file_is_one_line_not_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str, reason: str
) -> None:
    pairs_path = write_held_out_pairs(tmp_path)
    ranking_path = tmp_path / "ranking.json"
    ranking_path.write_text(content, encoding="utf-8")

    with pytest.raises(SystemExit, match=f"--ranking .*{reason}"):
        run_judge(monkeypatch, pairs_path, ["--dry-run", "--ranking", str(ranking_path)])


def test_a_ranking_of_other_code_or_too_few_chunks_is_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pairs_path = write_held_out_pairs(tmp_path)
    ranking_path = save_ranking(tmp_path, monkeypatch, pairs_path, hebrew_keyword="step_2")
    ranking_arguments = ["--dry-run", "--ranking", str(ranking_path), "--chunks-shown"]

    with pytest.raises(SystemExit, match="51 is more than the 50 chunks the ranking keeps"):
        run_judge(monkeypatch, pairs_path, [*ranking_arguments, "51"])

    stored = json.loads(ranking_path.read_text(encoding="utf-8"))
    stored["rankings"]["B01"]["en"][0][0] = "pkg/gone.py"
    ranking_path.write_text(json.dumps(stored), encoding="utf-8")
    with pytest.raises(SystemExit, match=r"--ranking .*not in this codebase \(pkg/gone.py\)"):
        run_judge(monkeypatch, pairs_path, [*ranking_arguments, "1"])


def test_two_pairs_files_never_share_a_ranking_file() -> None:
    first = search_ranking.make_ranking_path("org/model", Path("data/dev_pairs.json"))
    second = search_ranking.make_ranking_path("org/model", Path("data/heldout_pairs.json"))

    assert first.name == "search_ranking_org_model__dev_pairs.json"
    assert second.name == "search_ranking_org_model__heldout_pairs.json"


def test_vectors_are_cached_under_the_keys_of_code_retrieval(tmp_path: Path) -> None:
    """A key without the run settings or the query task line would mix vectors of two setups."""
    embedder = KeywordEmbedder(["alpha"])
    source = ModelSource(
        "keyword-model", "rev", embedder, embedder, False, query_kind_suffix="-task", settings="f32"
    )
    items = [make_item("C01", [ChunkReference("src/file0.py", "symbol0")])]
    rewrites = make_rewrites({text: ["alpha"] for text in items[0].texts.values()})

    rank_items(source, items, make_pool(["alpha"], {"C01": [0]}), rewrites, tmp_path)

    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "keyword-model__rev__chunks-header__f32.npz",
        "keyword-model__rev__queries-en-keywords-task__f32.npz",
        "keyword-model__rev__queries-he-keywords-task__f32.npz",
    ]
