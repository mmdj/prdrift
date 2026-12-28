"""Compare the saved eval runs: quality, dollars and time of each model and setup (PRD F-16).

Run from the repo root, after one or more runs of evals/run_evals.py:
    uv run python -m experiments.eval_summary

It reads the CSV of every run (evals/case_rows.py) and calls no model. The PR checks and the
requirement extraction have a table each: a check is paid for every PR, an extraction once per
version of a PRD. Runs with the same provider, model, prompt, k and code version share a line. How to
read the numbers:

- Right cases: cases with nothing wrong, out of all cases. A case that could not be run counts as
  not right. Precision and recall leave it out, as in the report of the run.
- Median $, p90 $ and median s: one case that could be run. For a PR it is the check and the
  embeddings; the search texts are paid once per requirement, so they have a column of their own.
- $ per right case: all dollars of the runs, failed calls and search texts too, by the right cases.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

import pandas as pd

from evals.case_rows import CaseRow
from evals.metrics import Share, compute_percentile
from evals.report import format_seconds, format_share
from evals.run_evals import CASE_ROWS_FILE_NAME, REPORTS_FOLDER, RESULTS_FOLDER

GROUP_COLUMNS = [
    "provider",
    "model",
    # A provider can stop being free; its old $ 0 must not pull down the median of the paid runs.
    "is_free_model",
    "prompt_version",
    "chunks_per_requirement",
    "code_version",
]
# Read as text: a commit hash such as 1234567 or 12345e6 would become a number.
TEXT_COLUMNS = ["run_name", "code_version", "case_id", "prompt_version"]
TITLE_BY_LEVEL = {
    "drift": "PR checks (paid for every PR)",
    "extraction": "Requirement extraction (paid once per version of a PRD)",
}
# Runs that differ in one of these measure different things.
CONDITION_NAMES = {
    "chunks_per_requirement": "k",
    "prompt_version": "prompt version",
    "search_model": "search model",
    "code_version": "code version",
}
TABLE_HEADER = (
    "| Provider, model | Prompt | k | Code | Runs | Right cases | Not run | Precision | Recall "
    "| Median $ | p90 $ | Median s | $ per right case | Total $: answers | search texts "
    "| embeddings |"
)


def find_row_files(results_folder: Path, reports_folder: Path) -> list[Path]:
    """Return the CSV of every run: next to the raw results and among the committed reports."""
    return sorted(results_folder.glob(f"*/{CASE_ROWS_FILE_NAME}")) + sorted(
        reports_folder.glob("*.csv")
    )


def read_run_rows(path: Path) -> pd.DataFrame:
    """Return the rows of one file; ValueError with its path when it is not a file of case rows."""
    try:
        return pd.read_csv(
            path,
            usecols=list(CaseRow.model_fields),
            dtype=dict.fromkeys(TEXT_COLUMNS, str),
        )
    except ValueError as error:
        # For example a file saved before a column was added.
        raise ValueError(f"{path}: {error}") from error


def read_case_rows(paths: Sequence[Path]) -> pd.DataFrame:
    """Return the rows of all files; a run saved in both folders is counted once."""
    tables = [read_run_rows(path) for path in paths]
    return pd.concat(tables, ignore_index=True).drop_duplicates(["run_name", "case_id"])


def choose_measured_rows(rows: pd.DataFrame) -> pd.DataFrame:
    """Leave out what has no price to measure: runs without an LLM and runs with cached answers."""
    return rows[rows["model"].notna() & ~rows["uses_cache"]]


def compute_p90(values: pd.Series) -> float:
    """Return the 90th percentile of the known values, or NaN when there is none."""
    known_values = values.dropna().tolist()
    if not known_values:
        return float("nan")
    return compute_percentile(known_values, 90)


def summarize_rows(rows: pd.DataFrame) -> pd.DataFrame:
    """Return one row per provider, model, prompt version, k and code version."""
    was_run = rows["outcome"] != "error"
    has_known_price = rows["unpriced_call_count"] == 0
    case_usd = rows["answer_usd"] + rows["embedding_usd"]
    # where() leaves NaN in the other rows, and a median skips NaN.
    prepared = rows.assign(
        was_not_run=~was_run,
        case_usd=case_usd.where(was_run & has_known_price),
        case_seconds=rows["seconds"].where(was_run),
    )
    return prepared.groupby(GROUP_COLUMNS, as_index=False).agg(
        run_count=("run_name", "nunique"),
        case_count=("case_id", "size"),
        right_count=("is_right", "sum"),
        not_run_count=("was_not_run", "sum"),
        precision_hits=("precision_hits", "sum"),
        precision_total=("precision_total", "sum"),
        recall_hits=("recall_hits", "sum"),
        recall_total=("recall_total", "sum"),
        median_usd=("case_usd", "median"),
        p90_usd=("case_usd", compute_p90),
        median_seconds=("case_seconds", "median"),
        answer_usd=("answer_usd", "sum"),
        search_text_usd=("search_text_usd", "sum"),
        embedding_usd=("embedding_usd", "sum"),
        paid_call_count=("paid_call_count", "sum"),
        unpriced_call_count=("unpriced_call_count", "sum"),
    )


def find_comparison_warnings(rows: pd.DataFrame) -> list[str]:
    """Say why the runs in one table are not a fair comparison; an empty list when they are."""
    warnings = []
    case_ids_by_run = {
        str(run_name): frozenset(run_rows["case_id"])
        for run_name, run_rows in rows.groupby("run_name")
    }
    if len(set(case_ids_by_run.values())) > 1:
        counts = ", ".join(
            f"{run_name} ({len(case_ids)} cases)" for run_name, case_ids in case_ids_by_run.items()
        )
        warnings.append(f"the runs have different sets of cases: {counts}")
    for column, name in CONDITION_NAMES.items():
        values = sorted(rows[column].dropna().unique())
        if len(values) > 1:
            warnings.append(f"the runs differ in {name}: {', '.join(map(str, values))}")
    return warnings


def format_group_dollars(value: float, group: pd.Series) -> str:
    """Return dollars, "free" when nothing in the group is paid, or "unknown"."""
    if group["paid_call_count"] == 0 and group["is_free_model"]:
        return "free"
    if pd.isna(value) or group["paid_call_count"] == group["unpriced_call_count"]:
        return "unknown"
    # Six digits: a check by a cheap model costs a few hundredths of a cent.
    return f"${value:.6f}"


def format_llm_dollars(value: float, group: pd.Series) -> str:
    """Return the dollars of the LLM calls: a free LLM stays "free" next to paid embeddings."""
    if group["is_free_model"]:
        return "free"
    return format_group_dollars(value, group)


def format_dollars_per_right_case(group: pd.Series) -> str:
    """Return all dollars of the group by its right cases."""
    total_usd = group["answer_usd"] + group["search_text_usd"] + group["embedding_usd"]
    if group["right_count"] == 0:
        return "n/a (none right)"
    text = format_group_dollars(total_usd / group["right_count"], group)
    if text.startswith("$") and group["unpriced_call_count"] > 0:
        # A paid call that reported no tokens is missing from the total.
        return f"at least {text}"
    return text


def format_group(group: pd.Series) -> str:
    """Return one table line."""
    median_seconds = None if pd.isna(group["median_seconds"]) else group["median_seconds"]
    cells = [
        f"{group['provider']}, {group['model']}",
        group["prompt_version"],
        str(group["chunks_per_requirement"]),
        group["code_version"],
        str(group["run_count"]),
        f"{group['right_count']} of {group['case_count']}",
        str(group["not_run_count"]),
        format_share(Share(int(group["precision_hits"]), int(group["precision_total"]))),
        format_share(Share(int(group["recall_hits"]), int(group["recall_total"]))),
        format_group_dollars(group["median_usd"], group),
        format_group_dollars(group["p90_usd"], group),
        format_seconds(median_seconds),
        format_dollars_per_right_case(group),
        format_llm_dollars(group["answer_usd"], group),
        format_llm_dollars(group["search_text_usd"], group),
        format_group_dollars(group["embedding_usd"], group),
    ]
    return f"| {' | '.join(cells)} |"


def build_summary(rows: pd.DataFrame) -> str:
    """Return a Markdown table for each level, with its warnings above it."""
    sections = []
    for level, title in TITLE_BY_LEVEL.items():
        level_rows = rows[rows["level"] == level]
        if level_rows.empty:
            continue
        if level == "extraction":
            # The extraction searches no code, so k must not split its lines or give a warning.
            level_rows = level_rows.assign(chunks_per_requirement="-")
        lines = [f"## {title}", ""]
        for warning in find_comparison_warnings(level_rows):
            lines += [f"WARNING, do not compare without care: {warning}.", ""]
        lines += [TABLE_HEADER, "|" + "---|" * (TABLE_HEADER.count("|") - 1)]
        lines += [format_group(group) for _, group in summarize_rows(level_rows).iterrows()]
        sections.append("\n".join(lines))
    return "\n\n".join(sections)


def parse_arguments(arguments: Sequence[str] | None = None) -> argparse.Namespace:
    """Read the command line."""
    parser = argparse.ArgumentParser(description="Compare the saved eval runs.")
    parser.add_argument("--results", type=Path, default=RESULTS_FOLDER, help="raw results folder")
    parser.add_argument("--reports", type=Path, default=REPORTS_FOLDER, help="committed reports")
    return parser.parse_args(arguments)


def main(arguments: Sequence[str] | None = None) -> int:
    """Command-line entry: print the summary; return 1 when there is nothing to summarize."""
    options = parse_arguments(arguments)
    paths = find_row_files(options.results, options.reports)
    if not paths:
        print(
            f"No {CASE_ROWS_FILE_NAME} in {options.results}: run evals.run_evals first",
            file=sys.stderr,
        )
        return 1
    try:
        all_rows = read_case_rows(paths)
    except (ValueError, OSError) as error:
        print(f"Cannot read the saved runs: {error}", file=sys.stderr)
        return 1
    rows = choose_measured_rows(all_rows)
    left_out_runs = sorted(set(all_rows["run_name"]) - set(rows["run_name"]))
    if left_out_runs:
        print(f"Left out, no LLM or cached answers: {', '.join(left_out_runs)}\n")
    if rows.empty:
        print("No run to summarize", file=sys.stderr)
        return 1
    print(build_summary(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
