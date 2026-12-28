from pathlib import Path
from typing import Any

import pytest

from evals.case_rows import CaseRow, write_case_rows
from experiments import eval_summary


def make_row(case_id: str = "case1", **fields: Any) -> CaseRow:
    """Return a right answer of a paid model for $0.01 in 2 seconds; fields change it."""
    defaults: dict[str, Any] = {
        "run_name": "run-1",
        "code_version": "1234567",
        "uses_cache": False,
        "case_id": case_id,
        "level": "drift",
        "provider": "anthropic",
        "model": "claude-haiku-4-5",
        "is_free_model": False,
        "prompt_version": "v4",
        "chunks_per_requirement": 20,
        "search_model": None,
        "outcome": "answered",
        "is_right": True,
        "precision_hits": 1,
        "precision_total": 1,
        "recall_hits": 1,
        "recall_total": 1,
        "input_tokens": 1000,
        "output_tokens": 100,
        "answer_usd": 0.01,
        "search_text_usd": 0.0,
        "embedding_usd": 0.0,
        "paid_call_count": 1,
        "unpriced_call_count": 0,
        "seconds": 2.0,
    }
    return CaseRow(**(defaults | fields))


FREE: dict[str, Any] = {
    "provider": "cloudflare",
    "model": "free-model",
    "is_free_model": True,
    "answer_usd": 0.0,
    "paid_call_count": 0,
}


@pytest.fixture
def summarize(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """Save each list of rows as one run and return what the command prints."""

    def save_and_summarize(*runs: list[CaseRow]) -> str:
        for rows in runs:
            write_case_rows(rows, tmp_path / "results" / rows[0].run_name / "cases.csv")
        assert eval_summary.main(make_arguments(tmp_path)) == 0
        return capsys.readouterr().out

    return save_and_summarize


def make_arguments(folder: Path) -> list[str]:
    return ["--results", str(folder / "results"), "--reports", str(folder / "reports")]


def read_table(output: str) -> list[dict[str, str]]:
    """Return the table lines as dicts from column name to cell."""
    lines = [
        [cell.strip() for cell in line.strip("|").split("|")]
        for line in output.splitlines()
        if line.startswith("| ")
    ]
    return [dict(zip(lines[0], cells, strict=True)) for cells in lines[1:]]


def test_median_p90_and_dollars_per_right_case(summarize):
    costs = [0.01, 0.02, 0.03, 0.04, 0.05, 0.06, 0.07, 0.08, 0.09, 0.95]
    rows = [
        make_row(f"case{number}", answer_usd=cost, is_right=number < 5, recall_hits=number % 2)
        for number, cost in enumerate(costs)
    ]

    (line,) = read_table(summarize(rows))

    assert line["Median $"] == "$0.055000"
    assert line["p90 $"] == "$0.090000"
    assert line["Right cases"] == "5 of 10"
    assert line["$ per right case"] == "$0.280000"
    assert line["Recall"].startswith("5 of 10 = 0.50")
    assert line["Median s"] == "2.0"


def test_a_failed_case_stays_in_the_denominator_and_its_dollars_in_the_price(summarize):
    failed = make_row(
        "case2", outcome="error", is_right=False, recall_hits=0, recall_total=0,
        answer_usd=0.03, seconds=300.0,
    )  # fmt: skip

    (line,) = read_table(summarize([make_row("case1"), failed]))

    assert line["Right cases"] == "1 of 2"
    assert line["Not run"] == "1"
    assert line["$ per right case"] == "$0.040000"
    # A timeout says nothing about the price and time of a usual PR.
    assert (line["Median $"], line["Median s"]) == ("$0.010000", "2.0")


def test_a_free_provider_is_free_not_zero_and_not_unknown(summarize):
    output = summarize([make_row(**FREE)])

    (line,) = read_table(output)
    dollar_cells = [cell for name, cell in line.items() if "$" in name]
    assert set(dollar_cells) == {"free"}
    assert "unknown" not in output


def test_a_free_llm_with_paid_embeddings_shows_only_the_embeddings_in_dollars(summarize):
    row = make_row(**(FREE | {"embedding_usd": 0.002, "paid_call_count": 1}))

    (line,) = read_table(summarize([row]))

    assert line["Total $: answers"] == "free"
    assert line["embeddings"] == line["Median $"] == "$0.002000"


def test_a_paid_call_without_token_counts_is_never_free(summarize):
    lost = make_row("case2", answer_usd=0.0, unpriced_call_count=1)

    (known_and_lost,) = read_table(summarize([make_row("case1"), lost]))
    assert known_and_lost["Median $"] == "$0.010000"
    assert known_and_lost["$ per right case"] == "at least $0.005000"

    (only_lost,) = read_table(summarize([lost]))
    assert only_lost["Median $"] == only_lost["$ per right case"] == "unknown"


def test_search_texts_are_apart_from_the_price_of_a_pr_but_in_the_total(summarize):
    (line,) = read_table(summarize([make_row(search_text_usd=0.05, embedding_usd=0.002)]))

    assert line["Median $"] == "$0.012000"
    assert line["search texts"] == "$0.050000"
    assert line["$ per right case"] == "$0.062000"


def test_no_right_case_has_no_price_per_right_case(summarize):
    (line,) = read_table(summarize([make_row(is_right=False)]))

    assert line["$ per right case"] == "n/a (none right)"


@pytest.mark.parametrize(
    ("other_run", "warning"),
    [
        ([make_row("case2", run_name="run-2")], "different sets of cases"),
        ([make_row(run_name="run-2", chunks_per_requirement=5)], "differ in k: 5, 20"),
        ([make_row(run_name="run-2", prompt_version="v3")], "differ in prompt version: v3, v4"),
        ([make_row(run_name="run-2", code_version="12e4567")], "code version: 1234567, 12e4567"),
    ],
)
def test_runs_that_measure_different_things_get_a_warning(summarize, other_run, warning):
    assert warning in summarize([make_row()], other_run)


def test_equal_runs_are_added_up_without_a_warning(summarize):
    output = summarize([make_row()], [make_row(run_name="run-2")])

    (line,) = read_table(output)
    assert (line["Runs"], line["Right cases"]) == ("2", "2 of 2")
    assert "WARNING" not in output


def test_each_code_version_has_its_own_line(summarize):
    output = summarize(
        [make_row(is_right=False, code_version="1111111")],
        [make_row(run_name="run-2", code_version="2222222")],
    )

    lines = [(line["Code"], line["Right cases"]) for line in read_table(output)]
    assert lines == [("1111111", "0 of 1"), ("2222222", "1 of 1")]


def test_free_runs_do_not_lower_the_price_of_the_paid_runs_of_the_same_model(summarize):
    paid = make_row(
        run_name="run-2",
        **(FREE | {"is_free_model": False, "answer_usd": 0.02, "paid_call_count": 1}),
    )

    output = summarize([make_row(**FREE)], [paid])

    assert [line["Median $"] for line in read_table(output)] == ["$0.020000", "free"]


def test_k_means_nothing_for_the_extraction(summarize):
    output = summarize(
        [make_row(level="extraction")],
        [make_row(level="extraction", run_name="run-2", chunks_per_requirement=5)],
    )

    (line,) = read_table(output)
    assert (line["k"], line["Runs"]) == ("-", "2")
    assert "WARNING" not in output


def test_prices_of_cheap_models_can_be_told_apart(summarize):
    output = summarize(
        [make_row(model="model-a", answer_usd=0.00026)],
        [make_row(model="model-b", answer_usd=0.00034, run_name="run-2")],
    )

    assert [line["Median $"] for line in read_table(output)] == ["$0.000260", "$0.000340"]


def test_another_model_or_k_or_level_has_its_own_line(summarize):
    output = summarize(
        [make_row(), make_row("prd-1", level="extraction", prompt_version="v5")],
        [make_row(run_name="run-2", **FREE)],
        [make_row(run_name="run-3", chunks_per_requirement=5)],
    )

    checks, _, extraction = output.partition("## Requirement extraction")
    assert [(line["Provider, model"], line["k"]) for line in read_table(checks)] == [
        ("anthropic, claude-haiku-4-5", "5"),
        ("anthropic, claude-haiku-4-5", "20"),
        ("cloudflare, free-model", "20"),
    ]
    assert len(read_table(extraction)) == 1


def test_runs_without_a_price_to_measure_are_named_and_left_out(summarize):
    output = summarize(
        [make_row()],
        [make_row(run_name="cached", uses_cache=True)],
        [make_row(run_name="retrieval", provider=None, model=None)],
    )

    assert "Left out, no LLM or cached answers: cached, retrieval" in output
    assert [line["Runs"] for line in read_table(output)] == ["1"]


def test_a_run_saved_also_among_the_reports_counts_once(summarize, tmp_path):
    write_case_rows([make_row()], tmp_path / "reports" / "run-1.csv")

    (line,) = read_table(summarize([make_row()]))

    assert (line["Runs"], line["Right cases"]) == ("1", "1 of 1")


def test_nothing_to_summarize_is_exit_code_1(tmp_path, capsys):
    assert eval_summary.main(make_arguments(tmp_path)) == 1
    assert "run evals.run_evals first" in capsys.readouterr().err

    write_case_rows([make_row(uses_cache=True)], tmp_path / "reports" / "run-1.csv")
    assert eval_summary.main(make_arguments(tmp_path)) == 1


def test_a_file_with_other_columns_is_a_message_not_a_traceback(tmp_path, capsys):
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "old.csv").write_text("case_id\ncase1\n", encoding="utf-8")

    assert eval_summary.main(make_arguments(tmp_path)) == 1
    message = capsys.readouterr().err
    assert "Cannot read the saved runs" in message
    assert "old.csv" in message
