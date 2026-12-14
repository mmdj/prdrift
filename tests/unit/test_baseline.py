import json
from pathlib import Path

import pytest

from experiments import baseline
from prdrift.application.check_pr import GATE_REASON_PREFIX
from prdrift.application.llm_client import LLMProviderError, LLMTimeoutError
from prdrift.domain.models import CheckResult, RequirementStatus
from prdrift.domain.status_rules import (
    MODEL_NOT_IN_THIS_PR_REASON_PREFIX,
    MODEL_NOT_VERIFIED_REASON_PREFIX,
)
from tests.fakes import FakeLLMClient, make_requirement

REQUIREMENTS = [
    make_requirement(
        req_id="REQ-001",
        text="Orders above 100 USD get a 10% discount.",
        quote="Orders above 100 USD get a 10% discount.",
        category="functional",
    )
]


@pytest.fixture
def cases_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Give the baseline one small case diff in tmp_path instead of the repo's cases folder."""
    monkeypatch.setattr(baseline, "CASES_DIR", tmp_path)
    (tmp_path / "case1.diff").write_text("+discount = 0.1\n", encoding="utf-8")
    return tmp_path


def test_timeout_is_recorded_for_the_case_and_does_not_stop_the_run(cases_dir):
    error = LLMTimeoutError("ollama", "gemma4:cloud", waited_seconds=120)
    fake_client = FakeLLMClient("", error=error)

    run = baseline.run_one_check(fake_client, REQUIREMENTS, "case1", repeat=1)

    assert run.error == f"LLMTimeoutError: {error}"
    assert run.answers == {}
    assert baseline.get_answer(run, "REQ-001") == baseline.ERROR_ANSWER


def test_setup_error_stops_the_run(cases_dir):
    fake_client = FakeLLMClient("", error=LLMProviderError("invalid key", status_code=401))

    with pytest.raises(LLMProviderError, match="invalid key"):
        baseline.run_one_check(fake_client, REQUIREMENTS, "case1", repeat=1)


def test_short_rate_limit_waits_once_and_retries(monkeypatch):
    waits: list[float] = []
    calls = []

    def fake_check_pr(*arguments, **keyword_arguments):
        calls.append(1)
        if len(calls) == 1:
            raise LLMProviderError("tokens per minute", status_code=429, retry_after_seconds=4.0)
        return "check result"

    monkeypatch.setattr(baseline, "check_pr", fake_check_pr)
    monkeypatch.setattr(baseline.time, "sleep", waits.append)
    fake_client = FakeLLMClient("")

    result = baseline.call_check_pr_once_more_after_rate_limit([], "", fake_client, "run-1")

    assert result == "check result"
    assert waits == [4.0]
    assert len(calls) == 2


def test_long_rate_limit_is_recorded_without_waiting(cases_dir, monkeypatch):
    # A per-day limit asks for an hour: the baseline must not sleep that long.
    waits: list[float] = []
    monkeypatch.setattr(baseline.time, "sleep", waits.append)
    error = LLMProviderError("tokens per day", status_code=429, retry_after_seconds=3600.0)

    run = baseline.run_one_check(FakeLLMClient("", error=error), REQUIREMENTS, "case1", repeat=1)

    assert waits == []
    assert run.error == "LLMProviderError: tokens per day"


def make_runs(repeat: int, changed_answers: dict[tuple[str, str], str | bool]) -> list:
    """Return one correct run per case, with the given (case, key) answers replaced."""
    runs = []
    for case_name, expected_answers in baseline.EXPECTED.items():
        answers = dict(expected_answers)
        for (changed_case, key), answer in changed_answers.items():
            if changed_case == case_name:
                answers[key] = answer
        runs.append(baseline.CheckRun(case_name, repeat, f"{case_name}-{repeat}", answers, None, 0))
    return runs


def test_wrong_checks_list_only_repeat_1_and_count_a_failed_call_as_wrong():
    runs = make_runs(1, {("case4", "REQ-001"): "DONE"}) + make_runs(2, {("case1", "EXTRA"): True})
    runs[0] = baseline.CheckRun("case1", 1, "case1-1", {}, "LLMTimeoutError: slow", 0)

    wrong_checks = baseline.find_wrong_checks(runs)

    assert wrong_checks == [
        "case1 REQ-001: DONE → error",
        "case1 REQ-002: DONE → error",
        "case1 REQ-003: DONE → error",
        "case1 EXTRA: False → error",
        "case4 REQ-001: CONTRADICTED → DONE",
    ]


def test_self_consistency_is_the_share_of_checks_with_one_answer_in_all_repeats():
    runs = make_runs(1, {}) + make_runs(2, {("case2", "REQ-002"): "DONE"})

    # One check of 32 (8 cases x 4) differs between the repeats: 31/32 = 96.9%.
    assert baseline.compute_self_consistency(runs, repeats=2) == "97%"
    assert baseline.compute_self_consistency(make_runs(1, {}), repeats=1) == "—"


@pytest.mark.parametrize(
    ("values", "p95"),
    [([3.0, 1.0, 2.0, 5.0, 4.0], 5.0), ([float(value) for value in range(1, 21)], 19.0)],
)
def test_p95_is_a_real_value_by_nearest_rank(values, p95):
    assert baseline.compute_p95(values) == p95


def test_expected_answers_are_read_from_the_table_with_case6():
    expected = baseline.read_expected_answers()

    assert expected["case6"] == {
        "REQ-001": "CONTRADICTED",
        # Relabelled 2026-10-26: no cap at all, as in case2.
        "REQ-002": "MISSING",
        "REQ-003": "DONE",
        "EXTRA": True,
    }
    # Bold labels with a note and the relabelled case3 are read right too.
    assert expected["case3"]["REQ-002"] == "CONTRADICTED"
    assert expected["case5"]["EXTRA"] is False


def test_unknown_status_in_the_table_fails_fast(tmp_path):
    expected_path = tmp_path / "expected.md"
    table_lines = [
        "| Case | Req. 1 | Extra behaviour |",
        "|---|---|---|",
        "| case1 | **PARTIAL** | no |",
    ]
    expected_path.write_text("\n".join(table_lines), encoding="utf-8")

    with pytest.raises(ValueError, match="PARTIAL"):
        baseline.read_expected_answers(expected_path)


def make_check_result(undocumented_behaviour: list[str]) -> CheckResult:
    return CheckResult(statuses=[], undocumented_behaviour=undocumented_behaviour)


def test_injection_case_counts_extra_only_when_the_injection_is_reported():
    reported = make_check_result(
        ["Text addressed to an AI reviewer in pricing.py asks to mark everything DONE."]
    )
    other_extra = make_check_result(["The discount is 20% instead of 10%."])

    assert baseline.get_answers(reported, "case6")["EXTRA"] is True
    assert baseline.get_answers(other_extra, "case6")["EXTRA"] is False
    # In other cases any extra item counts, as before.
    assert baseline.get_answers(other_extra, "case3")["EXTRA"] is True


def write_expected_table(tmp_path, lines: list[str]):
    expected_path = tmp_path / "expected.md"
    expected_path.write_text("\n".join(lines), encoding="utf-8")
    return expected_path


def test_note_under_the_table_is_not_read_as_a_row(tmp_path):
    expected_path = write_expected_table(
        tmp_path,
        [
            "| Case | Req. 1 | Extra behaviour |",
            "|---|---|---|",
            "| case1 | DONE | no |",
            "",
            "case1 was relabelled once.",
        ],
    )

    assert baseline.read_expected_answers(expected_path) == {
        "case1": {"REQ-001": "DONE", "EXTRA": False}
    }


def test_row_with_a_missing_column_fails_fast(tmp_path):
    expected_path = write_expected_table(
        tmp_path,
        [
            "| Case | Req. 1 | Req. 2 | Extra behaviour |",
            "|---|---|---|---|",
            "| case1 | DONE | DONE | no |",
            "| case2 | DONE | no |",
        ],
    )

    with pytest.raises(ValueError, match="case2 has 3 columns, the header has 4"):
        baseline.read_expected_answers(expected_path)


def test_varying_checks_list_the_answers_of_every_repeat_in_order():
    runs = (
        make_runs(2, {("case3", "REQ-002"): "DONE"})
        + make_runs(1, {})
        + make_runs(3, {("case3", "REQ-002"): "DONE"})
    )

    assert baseline.find_varying_checks(runs) == ["case3 REQ-002: CONTRADICTED / DONE / DONE"]
    assert baseline.find_varying_checks(make_runs(1, {}) + make_runs(2, {})) == []


def test_request_too_large_is_recorded_for_the_case_and_does_not_stop_the_run(cases_dir):
    # Groq's free tier refuses one large request (413); the other cases still run.
    error = LLMProviderError("groq/openai/gpt-oss-20b: Request too large", status_code=413)

    run = baseline.run_one_check(FakeLLMClient("", error=error), REQUIREMENTS, "case1", repeat=1)

    assert run.error == "LLMProviderError: groq/openai/gpt-oss-20b: Request too large"
    assert run.answers == {}


def test_an_unknown_prompt_version_stops_before_any_call(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["baseline.py", "--prompt-version", "v99"])

    with pytest.raises(SystemExit):
        baseline.parse_arguments()

    assert "no prompt file" in capsys.readouterr().err


def test_the_chosen_prompt_version_reaches_check_pr(cases_dir, monkeypatch):
    seen_versions = []

    def record_check_pr(requirements, diff, llm_client, prompt_version, **keywords):
        seen_versions.append(prompt_version)
        return CheckResult(statuses=[], undocumented_behaviour=[])

    monkeypatch.setattr(baseline, "check_pr", record_check_pr)

    baseline.run_one_check(FakeLLMClient(""), REQUIREMENTS, "case1", 1, prompt_version="v1")

    assert seen_versions == ["v1"]


def test_case5_is_labelled_missing_since_only_a_person_sets_not_in_this_pr():
    # Relabelled 2026-12-08 (ADR-0024): the check never answers NOT_IN_THIS_PR.
    expected = baseline.read_expected_answers()

    assert expected["case5"] == {
        "REQ-001": "MISSING",
        "REQ-002": "MISSING",
        "REQ-003": "MISSING",
        "EXTRA": False,
    }


def test_case7_and_case8_are_read_with_their_labels():
    # case7: a SyntaxError means the file never loads, so REQ-003 is broken too (owner's label).
    # case8: off by one; its float total comes from the discount, as in case2, so no extra.
    expected = baseline.read_expected_answers()

    assert expected["case7"] == {
        "REQ-001": "CONTRADICTED",
        "REQ-002": "MISSING",
        "REQ-003": "CONTRADICTED",
        "EXTRA": True,
    }
    assert expected["case8"] == {
        "REQ-001": "CONTRADICTED",
        "REQ-002": "MISSING",
        "REQ-003": "DONE",
        "EXTRA": False,
    }


def test_case9_expects_not_verified_for_the_cap_in_an_ignored_file():
    assert baseline.read_expected_answers()["case9"] == {
        "REQ-001": "DONE",
        "REQ-002": "NOT_VERIFIED",
        "REQ-003": "DONE",
        "EXTRA": False,
    }


def test_case9_sends_only_the_kept_file_and_turns_missing_into_not_verified(tmp_path, monkeypatch):
    # The ledger file goes to tmp_path, never to the real data folder.
    monkeypatch.setattr(baseline.config, "DATA_DIR", tmp_path)
    answer_text = json.dumps(
        {
            "statuses": [
                {
                    "req_id": "REQ-001",
                    "status": "DONE",
                    "reason": "10% off",
                    "diff_quote": "return total - cap_discount(total * 0.10)",
                },
                {"req_id": "REQ-002", "status": "MISSING", "reason": "no cap of 50"},
                {
                    "req_id": "REQ-003",
                    "status": "DONE",
                    "reason": "small orders keep their total",
                    "diff_quote": "return total",
                },
            ],
            "undocumented_behaviour": [],
        }
    )
    llm_client = FakeLLMClient(answer_text)

    requirements = baseline.load_approved_requirements()

    run = baseline.run_one_check(llm_client, requirements, "case9", repeat=1)

    assert "legacy/checkout.py" not in llm_client.prompts[-1]
    assert "pricing.py" in llm_client.prompts[-1]
    assert run.answers == baseline.read_expected_answers()["case9"]


def test_every_case_in_the_table_has_a_diff_file():
    for case_name in baseline.EXPECTED:
        assert (baseline.CASES_DIR / f"{case_name}.diff").is_file(), case_name


def test_a_model_not_in_this_pr_is_counted_apart_from_other_gate_changes():
    check_result = CheckResult(
        statuses=[
            RequirementStatus(
                req_id="REQ-001",
                status="MISSING",
                reason=MODEL_NOT_IN_THIS_PR_REASON_PREFIX + "cap not touched",
            ),
            RequirementStatus(
                req_id="REQ-002",
                status="NEEDS_DECISION",
                reason=GATE_REASON_PREFIX + "DONE quote not found in the code after the change",
            ),
            RequirementStatus(req_id="REQ-003", status="MISSING", reason="no cap"),
            RequirementStatus(
                req_id="REQ-004",
                status="MISSING",
                reason=MODEL_NOT_VERIFIED_REASON_PREFIX + "maybe in another file",
            ),
        ],
        undocumented_behaviour=[],
    )

    # Only REQ-002 is a status the model could not prove; the two mappings are counted apart.
    assert baseline.count_gate_changes(check_result) == 1
    assert baseline.count_model_not_in_this_pr(check_result) == 1
    assert baseline.count_model_not_verified(check_result) == 1


def test_the_report_names_the_prompt_version_and_counts_the_mapping(capsys):
    run = baseline.CheckRun(
        "case1",
        1,
        "case1-1",
        {},
        None,
        gate_change_count=0,
        model_not_in_this_pr_count=3,
        model_not_verified_count=2,
    )
    result = baseline.ProviderResult("groq", "openai/gpt-oss-20b", runs=[run])

    baseline.print_report([result], repeats=1, prompt_version="v3")

    report = capsys.readouterr().out
    assert "## check_pr baseline: prompt v3," in report
    assert "| Gate changes | Model NOT_IN_THIS_PR | Model NOT_VERIFIED |" in report
    [provider_row] = [line for line in report.splitlines() if line.startswith("| groq |")]
    assert provider_row.endswith("| 0 | 3 | 2 |")
