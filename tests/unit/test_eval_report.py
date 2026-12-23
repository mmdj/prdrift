from datetime import UTC, datetime

import pytest

from evals.case_result import CaseResult
from evals.metrics import Share, sum_case_cost
from evals.report import (
    MAX_QUOTE_CHARACTERS,
    RunInfo,
    build_report,
    describe_problems,
    format_case_cost,
    format_quote,
    format_share,
)
from prdrift.domain.models import Status
from tests.unit.test_eval_metrics import (
    make_drift,
    make_extraction,
    make_ledger_entry,
    make_result,
    make_retrieval,
)

RUN_INFO = RunInfo(
    started_at=datetime(2026, 12, 24, 6, 30, tzinfo=UTC),
    git_commit="41bfb3d-dirty",
    results_folder_name="20261224T063000Z_ollama_fake-model",
)


def build(*results: CaseResult) -> str:
    return build_report(results, RUN_INFO)


def test_a_share_is_shown_with_its_count_and_interval():
    assert format_share(Share(7, 9)) == "7 of 9 = 0.78 (0.45-0.96)"
    assert format_share(Share(0, 9)).startswith("0 of 9 = 0.00")
    assert format_share(Share(0, 0)) == "n/a"


def test_the_header_says_what_was_run():
    report = build(
        make_result(drift=make_drift((("DONE",), "DONE")), ledger_entries=[make_ledger_entry()]),
        make_result("prd-1", extraction=make_extraction(["REQ-001"], ["Rule 1."])),
    )

    assert report.startswith("# Eval report: ollama, fake-model\n")
    assert "- Started: 2026-12-24 06:30 UTC" in report
    assert "- Code version: `41bfb3d-dirty`" in report
    assert "- Cases: 2" in report
    # The extraction case has no ledger entry, as from a cache; its prompt is named all the same.
    assert "- Prompts: check_pr v4, extract_requirements v5" in report
    assert "- Search model: not used" in report
    assert "`evals/results/20261224T063000Z_ollama_fake-model/`" in report


def test_the_totals_have_one_row_per_level_and_say_how_to_read_the_intervals():
    report = build(
        make_result(drift=make_drift((("MISSING",), "MISSING"), (("DONE",), "MISSING"))),
        make_result("prd-1", extraction=make_extraction(["REQ-001", None], ["Rule 1."])),
        make_result("shop-code", retrieval=make_retrieval([3])),
    )

    assert "| extraction | 1 | 1 of 1 = 1.00 (0.05-1.00) | 1 of 2 = 0.50 (0.03-0.97) | 0.67 |" in (
        report
    )
    assert "| drift | 1 | 1 of 2 = 0.50 (0.03-0.97) | 1 of 1 = 1.00 (0.05-1.00) | 0.67 |" in report
    assert "| retrieval | 1 | - | @20: 1 of 1 = 1.00 (0.05-1.00) | - |" in report
    assert "The true uncertainty is larger than the interval" in report


def test_levels_that_were_not_run_have_no_section():
    retrieval = make_retrieval([1], [None, 2], unlabelled_count=3, chunk_count=10)

    report = build(make_result(retrieval=retrieval))

    assert "## Retrieval" in report
    assert "- Search model: fake-embedding-model" in report
    assert "without labelled code, not counted: 3" in report
    assert "| 5 | 2 of 2 = 1.00 (0.22-1.00) | 0 of 1 = 0.00 (0.00-0.95) | 0 |" in report
    # Ten chunks: the top 10 holds them all.
    assert "| 10 | n/a | n/a | 2 |" in report
    assert "## Extraction" not in report
    assert "## Drift" not in report


def test_the_drift_section_has_the_numbers_of_the_prd_targets():
    clean = make_drift((("DONE",), "DONE")).model_copy(
        update={"reported_undocumented_behaviour": ["Logs every order."]}
    )

    report = build(make_result(drift=clean), make_result("case2", drift=clean))

    assert "- Recall on critical requirements: n/a" in report
    assert "nothing is added: 1.00 (2 in 2 PRs)" in report
    assert "| `NEEDS_DECISION` | n/a | n/a | n/a |" in report
    assert "| functional | n/a | n/a | n/a |" in report


def test_false_alarms_without_a_clean_pull_request_are_undefined():
    report = build(make_result(drift=make_drift((("MISSING",), "MISSING"))))

    assert "nothing is added: n/a\n" in report


def test_clean_pull_requests_with_an_unusable_answer_are_named_as_left_out():
    unusable = make_drift((("DONE",), None), is_behaviour_right=False)

    report = build(
        make_result(outcome="invalid_answer", error="ValidationError: x", drift=unusable)
    )

    assert "nothing is added: n/a; left out for an unusable answer: 1\n" in report


def test_statuses_that_almost_no_case_expects_are_named():
    done: tuple[tuple[Status, ...], Status] = (("DONE",), "DONE")
    missing: tuple[tuple[Status, ...], Status] = (("MISSING",), "MISSING")
    five_done = make_drift(*[done] * 5)
    four_missing = make_drift(*[missing] * 4)

    report = build(make_result(drift=five_done), make_result("case2", drift=four_missing))

    assert "`MISSING` (4), `CONTRADICTED` (0), `NEEDS_DECISION` (0), `NOT_VERIFIED` (0)." in report
    assert "`DONE` (5)" not in report


def test_groups_are_apart():
    hebrew = make_result("prd-he", extraction=make_extraction([None], []))
    synthetic = make_result("prd-1", extraction=make_extraction(["REQ-001"], ["Rule 1."]))

    report = build(synthetic, hebrew.model_copy(update={"group": "hebrew"}))

    groups = report.partition("## Groups")[2].partition("## Cost")[0]
    assert "| synthetic | extraction | 1 | 1 of 1 = 1.00" in groups
    assert "| hebrew | extraction | 1 | n/a | 0 of 1 = 0.00" in groups
    assert "| real |" not in groups


def test_a_failed_case_is_named_and_its_message_stays_out_of_the_report():
    # The report is public; the message of a provider can hold an account id.
    failed = make_result(
        "case2", outcome="error", error="LLMProviderError: POST /accounts/0a1b2c/ai: 401"
    )
    invalid = make_result(
        "case3",
        outcome="invalid_answer",
        error="ValidationError: 1 validation error for CheckResult",
        drift=make_drift((("DONE",), None), is_behaviour_right=False),
    )

    report = build(failed, invalid)

    assert "**Not run, only the tokens and dollars they cost are counted:** case2." in report
    assert "| case2 | synthetic | hand_labelled | not run: LLMProviderError | no calls |" in report
    assert "unusable answer: ValidationError |" in report
    assert "0a1b2c" not in report
    assert "validation error for" not in report


def test_wrong_statuses_and_behaviour_are_named_per_case():
    drift = make_drift(
        (("DONE",), "DONE"),
        (("MISSING", "CONTRADICTED"), "DONE"),
        is_behaviour_right=False,
    )
    not_reported = drift.model_copy(update={"expected_undocumented_behaviour": ["Logs."]})
    reported = drift.model_copy(update={"reported_undocumented_behaviour": ["Logs."]})

    wrong_status = "REQ-002 DONE, expected MISSING or CONTRADICTED"
    assert describe_problems(make_result(drift=not_reported)) == [
        wrong_status,
        "undocumented behaviour not reported",
    ]
    assert describe_problems(make_result(drift=reported)) == [
        wrong_status,
        'reported as undocumented "Logs."',
    ]


def test_a_right_case_has_no_problems():
    assert describe_problems(make_result(drift=make_drift((("DONE",), "DONE")))) == []
    assert "| case1 | synthetic | hand_labelled | - | no calls |" in build(
        make_result(drift=make_drift((("DONE",), "DONE")))
    )


def test_missed_and_extra_requirements_and_code_are_named():
    extraction = make_extraction([None, "REQ-001"], ["Rule 2.", "Invented."])

    assert describe_problems(make_result(extraction=extraction)) == [
        'missed "Rule 1."',
        'extra "Invented."',
    ]
    assert describe_problems(make_result(retrieval=make_retrieval([None, 1]))) == [
        "REQ-001 did not find part\\_0"
    ]


def test_wrong_ambiguity_flags_are_named_with_their_direction():
    extraction = make_extraction(["REQ-001", "REQ-002"], ["Rule 1.", "Rule 2."])
    first, second = extraction.planted
    flagged = extraction.extracted[1].model_copy(update={"ambiguous": True})
    extraction = extraction.model_copy(
        update={
            "planted": [first.model_copy(update={"is_ambiguous": True}), second],
            "extracted": [extraction.extracted[0], flagged],
        }
    )
    result = make_result(extraction=extraction)

    assert describe_problems(result) == [
        'not flagged as ambiguous "Rule 1."',
        'wrongly flagged as ambiguous "Rule 2."',
    ]
    assert "flags on the found requirements: 0 of 2 = 0.00" in build(result)


def test_a_quote_of_the_model_stays_inside_its_table_cell():
    quote = format_quote("a | b\n\n# title <img src=x> " + "long " * 50)

    assert "\n" not in quote
    assert "<img" not in quote
    assert " | " not in quote
    assert quote.endswith('..."')
    assert format_quote("x" * MAX_QUOTE_CHARACTERS) == f'"{"x" * MAX_QUOTE_CHARACTERS}"'


@pytest.mark.parametrize(
    ("cost_usd", "text"),
    [
        (0.0006, "1200 + 300 tokens, $0.0012, 3.4 s"),
        (None, "1200 + 300 tokens, n/a, 3.4 s"),
    ],
)
def test_the_cost_of_a_case_is_one_line(cost_usd, text):
    result = make_result(ledger_entries=[make_ledger_entry(cost_usd)] * 2)

    assert format_case_cost(sum_case_cost(result)) == text


def test_the_cost_table_has_totals_medians_and_p95():
    results = [
        make_result(
            f"case{number}",
            drift=make_drift((("DONE",), "DONE")),
            ledger_entries=[make_ledger_entry(0.01, duration_ms=number * 1000)],
        )
        for number in (1, 2, 6)
    ]

    assert "| drift | 3 | 1800 / 450 | $0.0300 | $0.0100 | 2.0 | 6.0 |" in build(*results)


def test_the_cost_table_has_no_times_when_no_case_could_be_run():
    failed = make_result(
        outcome="error", error="LLMProviderError: x", ledger_entries=[make_ledger_entry()]
    )

    assert "| drift | 1 | 600 / 150 | n/a | n/a | n/a | n/a |" in build(failed)
