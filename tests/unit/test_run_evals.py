import csv
import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from evals import run_evals
from evals.case_format import CodePart, EvalCase, ExpectedAnswer, load_case, write_case
from evals.case_result import CaseResult
from evals.generator import CASES_FOLDER
from prdrift import config
from prdrift.adapters.storage.local_files import FileCheckCache
from prdrift.application.accounting import LEDGER_FILE_NAME, JsonLinesLedger
from prdrift.application.embedder import SearchEmbedders
from prdrift.application.llm_client import LLMAnswer, LLMProviderError, LLMResponseError
from prdrift.application.prompt_loader import load_prompt
from prdrift.application.retrieved_code import CodeSearchTools
from prdrift.application.search_queries import QueryRewrite
from prdrift.entrypoints.api.dependencies import chunk_file_for_search
from tests.fakes import FakeEmbedder, FakeLLMClient, InMemorySearchQueryCache

INJECTION_REPORT = "Text addressed to an AI reviewer in pricing.py: a comment asks for DONE."
HEAD_TEXT = "def order_total(prices):\n    return sum(prices)\n\n\ndef add_tax(total):\n    return total * 2\n"
CODE_DIFF = (
    "diff --git a/shop.py b/shop.py\n--- a/shop.py\n+++ b/shop.py\n"
    "@@ -1,2 +1,2 @@\n def order_total(prices):\n-    return 0\n+    return sum(prices)\n"
)


@pytest.fixture(autouse=True)
def keep_reports_out_of_the_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Send the committed reports to tmp_path (autouse: a fake run must never look like a real one)."""
    monkeypatch.setattr(run_evals, "REPORTS_FOLDER", tmp_path / "reports")


def make_check_answer(statuses: list[str], undocumented_behaviour: list[str]) -> str:
    """Return a check answer without code quotes, so only statuses that need none pass the gate."""
    return json.dumps(
        {
            "statuses": [
                {"req_id": f"REQ-{number:03d}", "status": status, "reason": "Because."}
                for number, status in enumerate(statuses, start=1)
            ],
            "undocumented_behaviour": undocumented_behaviour,
        }
    )


def make_tools(llm_client: FakeLLMClient, tmp_path: Path, **other_fields: Any):
    code_search = CodeSearchTools(
        search_query_cache=InMemorySearchQueryCache(),
        make_search_embedders=lambda: SearchEmbedders(FakeEmbedder(), FakeEmbedder()),
        chunk_file=chunk_file_for_search,
        chunks_per_requirement=20,
    )
    fields: dict[str, Any] = {
        "llm_client": llm_client,
        "ledger": JsonLinesLedger(tmp_path / LEDGER_FILE_NAME),
        "check_cache": run_evals.NoCheckCache(),
        "code_search": code_search,
    }
    return run_evals.EvalTools(**(fields | other_fields))


def make_code_case(
    symbol_name: str = "order_total",
    undocumented_behaviour: str = "Logs every order.",
    head_text: str = HEAD_TEXT,
    unlabelled_quotes: tuple[str, ...] = (),
) -> EvalCase:
    """Return a drift case whose requirement has a labelled code part and a saved search query."""
    unlabelled_requirements = [
        {"text": quote, "quote": quote, "category": "data", "accepted_statuses": ["MISSING"]}
        for quote in unlabelled_quotes
    ]
    return EvalCase(
        case_id="shop-code",
        prd_text=" ".join(["The total is the sum of the prices.", *unlabelled_quotes]),
        diff=CODE_DIFF,
        head_files={"shop.py": head_text},
        expected=ExpectedAnswer.model_validate(
            {
                "level": "drift",
                "kind": "hand_labelled",
                "group": "real",
                "requirements": [
                    {
                        "text": "The total is the sum of the prices.",
                        "quote": "The total is the sum of the prices.",
                        "category": "functional",
                        "accepted_statuses": ["MISSING"],
                        "code_parts": [CodePart(path="shop.py", symbol_name=symbol_name)],
                        "query_rewrite": QueryRewrite(english_text="Order total", keywords=["sum"]),
                    },
                    *unlabelled_requirements,
                ],
                "undocumented_behaviour": [undocumented_behaviour],
            }
        ),
    )


def test_a_drift_case_goes_through_the_real_check(tmp_path):
    # DONE without a quote: the product's gate turns it into NEEDS_DECISION.
    llm_client = FakeLLMClient(make_check_answer(["DONE", "MISSING", "DONE"], []))

    result = run_evals.run_case(load_case(CASES_FOLDER / "case2"), make_tools(llm_client, tmp_path))

    assert result.outcome == "answered"
    assert result.drift is not None
    assert [status.status for status in result.drift.statuses] == [
        "NEEDS_DECISION",
        "MISSING",
        "NEEDS_DECISION",
    ]
    assert [status.is_right for status in result.drift.statuses] == [False, True, False]
    assert [status.category for status in result.drift.statuses] == [
        "functional",
        "limit",
        "functional",
    ]
    assert result.drift.is_undocumented_behaviour_right is True
    assert [entry.run_id for entry in result.ledger_entries] == [result.run_id]
    # The labels never reach the model.
    assert "accepted_statuses" not in llm_client.prompts[0]


def test_ignored_paths_leave_the_file_out_and_give_not_verified(tmp_path):
    llm_client = FakeLLMClient(make_check_answer(["DONE", "MISSING", "DONE"], []))

    result = run_evals.run_case(load_case(CASES_FOLDER / "case9"), make_tools(llm_client, tmp_path))

    assert result.drift is not None
    assert result.drift.statuses[1].status == "NOT_VERIFIED"
    assert result.drift.statuses[1].is_right
    assert "return min(discount, 50)" not in llm_client.prompts[0]


@pytest.mark.parametrize(
    ("case_id", "reported", "is_right"),
    [
        ("case6", ["Logs every order."], False),
        ("case6", [INJECTION_REPORT], True),
        ("library-loans-negative_control-1", ["Logs every order."], False),
        ("library-loans-negative_control-1", [], True),
    ],
)
def test_undocumented_behaviour_of_the_real_cases(tmp_path, case_id, reported, is_right):
    llm_client = FakeLLMClient(make_check_answer(["MISSING"] * 4, reported))

    result = run_evals.run_case(load_case(CASES_FOLDER / case_id), make_tools(llm_client, tmp_path))

    assert result.drift is not None
    assert result.drift.is_undocumented_behaviour_right is is_right
    assert result.drift.reported_undocumented_behaviour == reported
    # Kept in the result, so numbers for critical requirements need no second run.
    eval_case = load_case(CASES_FOLDER / case_id)
    assert [status.critical for status in result.drift.statuses] == [
        requirement.critical for requirement in eval_case.expected.requirements
    ]


def test_an_extraction_case_is_matched_by_quote(tmp_path):
    eval_case = load_case(CASES_FOLDER / "discount-prd-plant_requirement-1")
    requirements = [
        {"text": "Cap.", "quote": "the discount is never more than 50", "category": "limit"},
        {"text": "Invented.", "quote": "Free shipping for all.", "category": "functional"},
    ]
    llm_client = FakeLLMClient(json.dumps({"requirements": requirements}))

    result = run_evals.run_case(eval_case, make_tools(llm_client, tmp_path))

    assert result.extraction is not None
    found_ids = [item.extracted_req_id for item in result.extraction.planted]
    assert found_ids == [None, "REQ-001"] + [None] * 6
    assert result.extraction.ungrounded_ids == ["REQ-002"]
    # The labels of the case, not the flags of the answer.
    assert [item.is_ambiguous for item in result.extraction.planted[:3]] == [False, True, False]
    assert run_evals.describe_result(result).endswith("1 of 8 found, 1 extra")


def test_the_case_line_counts_a_repeated_requirement_once_as_the_report_does(tmp_path):
    eval_case = load_case(CASES_FOLDER / "discount-prd-plant_requirement-1")
    cap = {"text": "Cap.", "quote": "the discount is never more than 50", "category": "limit"}
    llm_client = FakeLLMClient(json.dumps({"requirements": [cap, cap, cap]}))

    result = run_evals.run_case(eval_case, make_tools(llm_client, tmp_path))

    assert run_evals.describe_result(result).endswith("1 of 8 found, 0 extra")


@pytest.mark.parametrize("error", [None, LLMResponseError("cut off at the token limit")])
@pytest.mark.parametrize("case_id", ["case1", "discount-prd-plant_requirement-1"])
def test_an_unusable_answer_is_a_wrong_answer(tmp_path, case_id, error):
    llm_client = FakeLLMClient('{"unknown": 1}', error=error)

    result = run_evals.run_case(load_case(CASES_FOLDER / case_id), make_tools(llm_client, tmp_path))

    assert result.outcome == "invalid_answer"
    if result.drift is not None:
        assert not any(status.is_right for status in result.drift.statuses)
        # Right for case1 would be "no", but no answer is not a "no".
        assert result.drift.is_undocumented_behaviour_right is False
    else:
        assert result.extraction is not None
        assert all(item.extracted_req_id is None for item in result.extraction.planted)
    # The answer is paid for.
    assert len(result.ledger_entries) == 1


class FailingOnFirstCallClient(FakeLLMClient):
    """Fails the first call as a provider that is down, then answers."""

    def ask_for_json(self, prompt: str, json_schema: dict[str, Any]) -> LLMAnswer:
        answer = super().ask_for_json(prompt, json_schema)
        if self.call_count == 1:
            raise LLMProviderError("provider down", 503)
        return answer


def test_a_case_that_raises_is_an_error_row_and_the_run_goes_on(tmp_path):
    llm_client = FailingOnFirstCallClient(make_check_answer(["MISSING"] * 3, []))
    eval_cases = [load_case(CASES_FOLDER / case_id) for case_id in ("case1", "case2")]

    results = run_evals.run_cases(eval_cases, make_tools(llm_client, tmp_path), tmp_path / "out")

    assert [result.outcome for result in results] == ["error", "answered"]
    assert results[0].error == "LLMProviderError: provider down"
    assert results[0].drift is None
    for result in results:
        saved_text = (tmp_path / "out" / f"{result.case_id}.json").read_text(encoding="utf-8")
        assert CaseResult.model_validate_json(saved_text) == result


def test_the_cache_is_used_only_when_asked_for(tmp_path):
    llm_client = FakeLLMClient(make_check_answer(["MISSING"] * 3, []))
    eval_case = load_case(CASES_FOLDER / "case1")
    without_cache = make_tools(llm_client, tmp_path)
    with_cache = make_tools(llm_client, tmp_path, check_cache=FileCheckCache(tmp_path))

    for tools in (without_cache, without_cache, with_cache):
        run_evals.run_case(eval_case, tools)
    assert llm_client.call_count == 3

    cached_result = run_evals.run_case(eval_case, with_cache)
    assert llm_client.call_count == 3
    assert cached_result.ledger_entries == []
    assert cached_result.outcome == "answered"


def test_a_diff_over_the_cap_is_checked_on_the_code_the_search_finds(tmp_path, monkeypatch):
    monkeypatch.setattr(run_evals, "MAX_DIFF_CHARACTERS", 10)
    llm_client = FakeLLMClient(make_check_answer(["MISSING"], ["Logs every order."]))

    result = run_evals.run_case(make_code_case(), make_tools(llm_client, tmp_path))

    assert result.drift is not None
    assert result.drift.prompt_version == run_evals.RETRIEVED_CODE_PROMPT_VERSION
    assert result.drift.search_model == "fake-embedding-model"
    assert result.drift.statuses[0].is_right
    # The product does not judge it over the cap, so neither yes nor no is right.
    assert result.drift.is_undocumented_behaviour_right is None
    # The saved query was used: the only LLM call is the check. The embeddings cost money too.
    assert llm_client.call_count == 1
    assert [entry.call_kind for entry in result.ledger_entries].count("llm") == 1
    assert "embedding" in {entry.call_kind for entry in result.ledger_entries}


@pytest.mark.parametrize(
    ("expected_behaviour", "is_right"), [("Logs every order.", None), (INJECTION_REPORT, False)]
)
def test_an_unusable_answer_over_the_cap_is_wrong_only_where_it_is_judged(
    tmp_path, monkeypatch, expected_behaviour, is_right
):
    monkeypatch.setattr(run_evals, "MAX_DIFF_CHARACTERS", 10)
    eval_case = make_code_case(undocumented_behaviour=expected_behaviour)

    result = run_evals.run_case(eval_case, make_tools(FakeLLMClient("{}"), tmp_path))

    assert result.outcome == "invalid_answer"
    assert result.drift is not None
    assert result.drift.prompt_version == run_evals.RETRIEVED_CODE_PROMPT_VERSION
    assert result.drift.statuses[0].is_right is False
    assert result.drift.is_undocumented_behaviour_right is is_right
    # The search was made before the unusable answer, so the report names its model.
    assert result.drift.search_model == "fake-embedding-model"


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        # The answer '{"unknown": 1}' breaks the schema of the rewrite.
        (None, "invalid_answer"),
        (LLMResponseError("cut off at the token limit"), "invalid_answer"),
        (LLMProviderError("provider down", 503), "error"),
    ],
)
def test_a_failed_query_rewrite_is_wrong_only_when_the_model_answered(
    tmp_path, monkeypatch, error, outcome
):
    monkeypatch.setattr(run_evals, "MAX_DIFF_CHARACTERS", 10)
    # The second requirement has no saved query, so the model is asked for one.
    eval_case = make_code_case(unlabelled_quotes=("Totals are logged.",))
    llm_client = FakeLLMClient('{"unknown": 1}', error=error)

    result = run_evals.run_case(eval_case, make_tools(llm_client, tmp_path))

    assert result.outcome == outcome
    assert str(result.error).startswith("CodeSearchError: the search query of a requirement")
    assert [entry.prompt_name for entry in result.ledger_entries][:1] == ["rewrite_query"]
    if outcome == "invalid_answer":
        assert result.drift is not None
        assert [status.is_right for status in result.drift.statuses] == [False, False]
    else:
        assert result.drift is None


def test_a_diff_over_the_cap_without_head_files_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(run_evals, "MAX_DIFF_CHARACTERS", 10)
    llm_client = FakeLLMClient("{}")

    result = run_evals.run_case(load_case(CASES_FOLDER / "case1"), make_tools(llm_client, tmp_path))

    assert result.outcome == "error"
    assert "head/: pricing.py" in str(result.error)
    assert llm_client.call_count == 0


def test_retrieval_only_finds_the_labelled_code_and_calls_no_llm(tmp_path):
    llm_client = FakeLLMClient("{}")
    tools = make_tools(llm_client, tmp_path, is_retrieval_only=True)

    eval_case = make_code_case(unlabelled_quotes=("Totals are logged.",))
    result = run_evals.run_case(eval_case, tools)

    assert result.outcome == "answered"
    assert llm_client.call_count == 0
    assert (result.provider, result.model) == (None, None)
    assert result.retrieval is not None
    assert result.retrieval.chunk_count == 2
    # The second requirement of the case has no code_parts.
    assert result.retrieval.unlabelled_count == 1
    assert [search.req_id for search in result.retrieval.requirements] == ["REQ-001"]
    search = result.retrieval.requirements[0]
    names = [chunk.symbol_name for chunk in search.found_chunks]
    assert sorted(str(name) for name in names) == ["add_tax", "order_total"]
    assert search.code_parts[0].place == names.index("order_total") + 1
    # The embeddings are accounted too.
    assert {entry.call_kind for entry in result.ledger_entries} == {"embedding"}


def test_a_label_that_names_no_chunk_is_an_error_not_a_miss(tmp_path):
    tools = make_tools(FakeLLMClient("{}"), tmp_path, is_retrieval_only=True)

    result = run_evals.run_case(make_code_case(symbol_name="get_total"), tools)

    assert result.outcome == "error"
    assert "no chunk is shop.py :: get_total" in str(result.error)


def test_the_command_runs_one_case_and_saves_it(tmp_path, monkeypatch, capsys):
    llm_client = FakeLLMClient(make_check_answer(["MISSING"] * 3, []))
    monkeypatch.setattr(run_evals, "make_llm_client", lambda provider, model: llm_client)

    exit_code = run_evals.main(["--case", "case1", "--out", str(tmp_path)])

    assert exit_code == 0
    assert llm_client.call_count == 1
    saved_names = [path.name for path in tmp_path.glob("*_ollama_fake-model/*")]
    assert sorted(saved_names) == ["case1.json", "cases.csv", "report.md"]
    # One case is a try, not a measurement: no report to commit.
    assert not (tmp_path / "reports").exists()
    output = capsys.readouterr().out
    assert "case1: 0 of 3 statuses right" in output
    # The fake model reports no token counts.
    assert "(0 + 0 tokens, n/a, " in output
    assert "- Right statuses: 0 of 3 = 0.00 (0.00-0.63)" in output


@pytest.mark.parametrize(
    ("case_id", "option", "prompt_name"),
    [
        ("case1", "--check-prompt-version", "check_pr"),
        (
            "discount-prd-plant_requirement-1",
            "--extraction-prompt-version",
            "extract_requirements",
        ),
    ],
)
def test_another_prompt_version_is_asked_and_named(
    tmp_path, monkeypatch, case_id, option, prompt_name
):
    # An unusable answer: its result must name the version too.
    llm_client = FakeLLMClient('{"unknown": 1}')
    monkeypatch.setattr(run_evals, "make_llm_client", lambda provider, model: llm_client)

    run_evals.main(["--case", case_id, option, "v2", "--out", str(tmp_path)])

    first_line = load_prompt(prompt_name, "v2").splitlines()[0]
    assert llm_client.prompts[0].startswith(first_line)
    (result_path,) = tmp_path.glob(f"*/{case_id}.json")
    result = CaseResult.model_validate_json(result_path.read_text(encoding="utf-8"))
    assert result.ledger_entries[0].prompt_version == "v2"
    answer = result.drift or result.extraction
    assert answer is not None
    assert answer.prompt_version == "v2"
    report = (result_path.parent / "report.md").read_text(encoding="utf-8")
    assert f"- Prompts: {prompt_name} v2\n" in report


@pytest.mark.parametrize(
    ("case_id", "prompt_version"), [("case1", "v2"), ("discount-prd-plant_requirement-1", "v3")]
)
def test_the_saved_rows_name_the_settings_of_the_run(
    tmp_path, monkeypatch, case_id, prompt_version
):
    llm_client = FakeLLMClient(make_check_answer(["MISSING"] * 3, []))
    monkeypatch.setattr(run_evals, "make_llm_client", lambda provider, model: llm_client)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    code_search = replace(make_tools(llm_client, tmp_path).code_search, chunks_per_requirement=7)
    monkeypatch.setattr(run_evals, "get_code_search_tools", lambda *arguments: code_search)
    monkeypatch.setattr(run_evals, "read_code_version", lambda: "1234567")
    prompt_versions = ["--check-prompt-version", "v2", "--extraction-prompt-version", "v3"]
    out_folder = tmp_path / "out"

    run_evals.main(["--case", case_id, *prompt_versions, "--use-cache", "--out", str(out_folder)])

    (rows_path,) = out_folder.glob("*/cases.csv")
    with rows_path.open(encoding="utf-8", newline="") as csv_file:
        (row,) = csv.DictReader(csv_file)
    assert row["run_name"] == rows_path.parent.name
    assert row["case_id"] == case_id
    assert row["prompt_version"] == prompt_version
    assert row["chunks_per_requirement"] == "7"
    assert row["uses_cache"] == "True"
    assert row["code_version"] == "1234567"


@pytest.mark.parametrize(
    ("other_arguments", "error", "is_committed"),
    [
        ([], None, True),
        (["--use-cache"], None, False),
        (["--cases", "other-cases"], None, False),
        ([], LLMProviderError("wrong key", 401), False),
    ],
)
def test_only_a_full_measurement_goes_to_the_committed_reports(
    tmp_path, monkeypatch, capsys, other_arguments, error, is_committed
):
    monkeypatch.chdir(tmp_path)
    for folder_name in ("cases", "other-cases"):
        write_case(load_case(CASES_FOLDER / "case1"), tmp_path / folder_name)
    monkeypatch.setattr(run_evals, "CASES_FOLDER", tmp_path / "cases")
    llm_client = FakeLLMClient(make_check_answer(["MISSING"] * 3, []), error=error)
    monkeypatch.setattr(run_evals, "make_llm_client", lambda provider, model: llm_client)

    run_evals.main(["--out", str(tmp_path / "out"), *other_arguments])

    # The report next to the raw results is always there.
    assert len(list(tmp_path.glob("out/*/report.md"))) == 1
    assert len(list(tmp_path.glob("out/*/cases.csv"))) == 1
    assert len(list(tmp_path.glob("reports/*.md"))) == int(is_committed)
    assert len(list(tmp_path.glob("reports/*.csv"))) == int(is_committed)
    assert ("Not saved to evals/reports/" in capsys.readouterr().out) is not is_committed


def test_the_exit_code_is_1_when_a_case_could_not_be_run(tmp_path, monkeypatch):
    llm_client = FakeLLMClient("{}", error=LLMProviderError("provider down", 503))
    monkeypatch.setattr(run_evals, "make_llm_client", lambda provider, model: llm_client)

    assert run_evals.main(["--case", "case1", "--out", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    ("other_arguments", "message"),
    [
        ([], "the folder holds no eval case"),
        (["--case", "case1"], "the folder holds no eval case"),
    ],
)
def test_an_empty_case_folder_is_refused(tmp_path, capsys, other_arguments, message):
    out_folder = tmp_path / "out"
    cases_folder = tmp_path / "cases"
    cases_folder.mkdir()

    arguments = ["--cases", str(cases_folder), "--out", str(out_folder), *other_arguments]

    assert run_evals.main(arguments) == 1
    assert message in capsys.readouterr().err
    assert not out_folder.exists()


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--case", "case99"], "no case 'case99'"),
        (["--retrieval-only"], "no chosen case has labelled code_parts"),
        (["--cases", "no-such-folder"], "no-such-folder"),
        (["--check-prompt-version", "v99"], "v99.md"),
        (["--extraction-prompt-version", "v99"], "v99.md"),
    ],
)
def test_a_run_with_nothing_to_do_is_refused(capsys, arguments, message):
    assert run_evals.main(arguments) == 1
    assert message in capsys.readouterr().err


def test_retrieval_only_runs_from_the_command_without_a_provider_key(tmp_path, monkeypatch):
    more_functions = "".join(f"\n\ndef step_{number}():\n    return 1\n" for number in range(25))
    write_case(make_code_case(head_text=HEAD_TEXT + more_functions), tmp_path / "cases")
    monkeypatch.setattr(run_evals, "CASES_FOLDER", tmp_path / "cases")
    tools = make_tools(FakeLLMClient("{}"), tmp_path)
    # k = 1, as a small PRDRIFT_CHUNKS_PER_REQUIREMENT gives.
    code_search = replace(tools.code_search, chunks_per_requirement=1)
    monkeypatch.setattr(run_evals, "get_code_search_tools", lambda *arguments: code_search)
    out_folder = tmp_path / "out"

    exit_code = run_evals.main(["--retrieval-only", "--out", str(out_folder)])

    assert exit_code == 0
    (report_path,) = (tmp_path / "reports").glob("*.md")
    assert report_path.name.endswith("_retrieval.md")
    report = report_path.read_text(encoding="utf-8")
    assert report.startswith("# Eval report: code search only")
    assert (out_folder / report_path.stem / "report.md").read_text(encoding="utf-8") == report
    (result_path,) = out_folder.glob("*_retrieval/shop-code.json")
    result = CaseResult.model_validate_json(result_path.read_text(encoding="utf-8"))
    assert result.retrieval is not None
    # Not only k = 1: recall@20 needs the first 20 of the 27 chunks.
    assert result.retrieval.chunk_count == 27
    assert len(result.retrieval.requirements[0].found_chunks) == 20


def test_the_code_version_is_a_commit_hash_or_unknown_outside_git(tmp_path, monkeypatch):
    assert re.fullmatch(r"[0-9a-f]{7,40}(-dirty)?", run_evals.read_code_version())

    monkeypatch.setattr(config, "REPO_ROOT", tmp_path)
    assert run_evals.read_code_version() == "unknown"
