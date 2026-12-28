import csv

import pytest

from evals.case_rows import CaseRow, RunSettings, make_case_row, write_case_rows
from prdrift.domain.models import Status
from tests.unit.test_eval_metrics import (
    make_drift,
    make_extraction,
    make_ledger_entry,
    make_result,
    make_retrieval,
)

SETTINGS = RunSettings(
    run_name="20261228T080000Z_anthropic_fake",
    code_version="41bfb3d",
    extraction_prompt_version="v5",
    check_prompt_version="v4",
    chunks_per_requirement=20,
    uses_cache=False,
)
ANTHROPIC = {"provider": "anthropic", "model": "claude-haiku-4-5"}
VOYAGE = {"provider": "voyage", "model": "voyage:voyage-4", "call_kind": "embedding"}


def make_entry(cost_usd: float | None = None, **fields):
    return make_ledger_entry(cost_usd, 1000).model_copy(update=ANTHROPIC | fields)


def make_paid_result(**answer):
    return make_result(**answer).model_copy(update=ANTHROPIC)


def test_the_dollars_are_split_into_answer_search_texts_and_embeddings():
    entries = [
        make_entry(0.04, prompt_name="check_pr"),
        make_entry(0.02, prompt_name="check_pr"),
        make_entry(0.005, prompt_name="rewrite_query"),
        make_entry(0.001, prompt_name="embeddings", **VOYAGE),
    ]

    row = make_case_row(
        make_paid_result(drift=make_drift((("DONE",), "DONE")), ledger_entries=entries), SETTINGS
    )

    assert row.answer_usd == pytest.approx(0.06)
    assert row.search_text_usd == pytest.approx(0.005)
    assert row.embedding_usd == pytest.approx(0.001)
    assert (row.paid_call_count, row.unpriced_call_count) == (4, 0)
    assert row.seconds == 4.0


@pytest.mark.parametrize(
    ("provider", "model"), [("cloudflare", "cloudflare:@cf/baai/bge-m3"), ("local", "BAAI/bge-m3")]
)
def test_embeddings_that_cost_nothing_are_not_paid_calls(provider, model):
    cost_usd = 0.0 if provider == "local" else None
    entry = make_entry(cost_usd, provider=provider, model=model, call_kind="embedding")

    row = make_case_row(make_paid_result(ledger_entries=[entry]), SETTINGS)

    assert (row.embedding_usd, row.paid_call_count, row.unpriced_call_count) == (0.0, 0, 0)


def test_a_free_model_is_told_from_a_paid_call_without_a_price():
    free_entry = make_entry(provider="cloudflare", model="any")
    free_result = make_result(ledger_entries=[free_entry]).model_copy(
        update={"provider": "cloudflare", "model": "any"}
    )
    paid_result = make_paid_result(outcome="error", ledger_entries=[make_entry()])

    free = make_case_row(free_result, SETTINGS)
    paid = make_case_row(paid_result, SETTINGS)

    assert (free.is_free_model, free.paid_call_count, free.unpriced_call_count) == (True, 0, 0)
    assert (paid.is_free_model, paid.paid_call_count, paid.unpriced_call_count) == (False, 1, 1)


def test_a_case_is_right_only_when_nothing_is_wrong_in_it():
    done: tuple[tuple[Status, ...], Status] = (("DONE",), "DONE")
    right = make_case_row(make_result(drift=make_drift(done)), SETTINGS)
    wrong_behaviour = make_drift(done, is_behaviour_right=False).model_copy(
        update={"reported_undocumented_behaviour": ["Logs every order."]}
    )
    failed = make_result(outcome="error", error="LLMProviderError: account 123 is blocked")

    assert right.is_right
    assert not make_case_row(make_result(drift=wrong_behaviour), SETTINGS).is_right
    failed_row = make_case_row(failed, SETTINGS)
    assert not failed_row.is_right
    assert (failed_row.precision_total, failed_row.recall_total) == (0, 0)
    # The file may be committed, and the text of a provider may name an account.
    assert "123" not in failed_row.model_dump_json()


def test_the_counts_and_the_prompt_follow_the_level():
    drift = make_drift((("MISSING",), "MISSING"), (("DONE",), "MISSING"))
    extraction = make_extraction(["REQ-001", None], ["Rule 1."])

    drift_row = make_case_row(make_result(drift=drift), SETTINGS)
    extraction_row = make_case_row(make_result(extraction=extraction), SETTINGS)

    assert drift_row.prompt_version == "v4"
    assert (drift_row.precision_hits, drift_row.precision_total) == (1, 2)
    assert (drift_row.recall_hits, drift_row.recall_total) == (1, 1)
    assert extraction_row.prompt_version == "v5"
    assert (extraction_row.precision_hits, extraction_row.precision_total) == (1, 1)
    assert (extraction_row.recall_hits, extraction_row.recall_total) == (1, 2)


def test_the_csv_has_a_header_and_an_empty_cell_for_none(tmp_path):
    result = make_result(retrieval=make_retrieval([1])).model_copy(
        update={"provider": None, "model": None}
    )
    path = tmp_path / "new" / "cases.csv"

    write_case_rows([make_case_row(result, SETTINGS)], path)

    with path.open(encoding="utf-8", newline="") as csv_file:
        (line,) = csv.DictReader(csv_file)
    assert list(line) == list(CaseRow.model_fields)
    assert (line["provider"], line["model"], line["is_free_model"]) == ("", "", "False")
    assert line["search_model"] == "fake-embedding-model"
