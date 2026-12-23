import pytest

from evals.case_format import CodePart
from evals.case_result import (
    CaseResult,
    CodePartResult,
    DriftCaseResult,
    ExtractionCaseResult,
    PlantedRequirementResult,
    RequirementSearchResult,
    RetrievalCaseResult,
    StatusResult,
)
from evals.metrics import (
    PrecisionRecall,
    Share,
    compute_exact_interval,
    compute_metrics,
    describe_metrics,
    format_case_cost,
    format_share,
    sum_case_cost,
)
from prdrift.application.accounting import LedgerEntry
from prdrift.domain.models import Status
from tests.fakes import make_requirement


def make_result(case_id: str = "case1", **answer) -> CaseResult:
    return CaseResult(
        case_id=case_id,
        level="extraction" if "extraction" in answer else "drift",
        kind="hand_labelled",
        group="synthetic",
        provider="ollama",
        model="fake-model",
        run_id="run-1",
        **({"outcome": "answered", "ledger_entries": []} | answer),
    )


def make_extraction(
    planted_ids: list[str | None], quotes: list[str], ungrounded_ids: tuple[str, ...] = ()
) -> ExtractionCaseResult:
    """Return an extraction: which requirement matched each planted one, and all the quotes."""
    return ExtractionCaseResult(
        prompt_version="v5",
        planted=[
            PlantedRequirementResult(quote=f"Rule {number}.", extracted_req_id=req_id)
            for number, req_id in enumerate(planted_ids, start=1)
        ],
        extracted=[
            make_requirement(f"REQ-{number:03d}", quote=quote)
            for number, quote in enumerate(quotes, start=1)
        ],
        ungrounded_ids=list(ungrounded_ids),
    )


def make_drift(
    *answers: tuple[tuple[Status, ...], Status | None], is_behaviour_right: bool | None = True
) -> DriftCaseResult:
    """Return a drift answer from pairs (accepted statuses, given status)."""
    return DriftCaseResult(
        prompt_version="v4",
        statuses=[
            StatusResult(
                req_id=f"REQ-{number:03d}",
                text="Some rule.",
                category="functional",
                critical=False,
                accepted_statuses=accepted,
                status=status,
                is_right=status in accepted,
            )
            for number, (accepted, status) in enumerate(answers, start=1)
        ],
        expected_undocumented_behaviour=[],
        reported_undocumented_behaviour=[],
        is_undocumented_behaviour_right=is_behaviour_right,
    )


def make_retrieval(
    *places: list[int | None], unlabelled_count: int = 0, chunk_count: int = 100
) -> RetrievalCaseResult:
    """Return a search result from the places of each requirement's code parts."""
    return RetrievalCaseResult(
        search_model="fake-embedding-model",
        chunk_count=chunk_count,
        unlabelled_count=unlabelled_count,
        requirements=[
            RequirementSearchResult(
                req_id=f"REQ-{number:03d}",
                text="Some rule.",
                code_parts=[
                    CodePartResult(
                        code_part=CodePart(path="shop.py", symbol_name=f"part_{index}"), place=place
                    )
                    for index, place in enumerate(part_places)
                ],
                found_chunks=[],
            )
            for number, part_places in enumerate(places, start=1)
        ],
    )


def compute_extraction(*extractions: ExtractionCaseResult):
    metrics = compute_metrics([make_result(extraction=item) for item in extractions]).extraction
    assert metrics is not None
    return metrics


def compute_drift(*drifts: DriftCaseResult):
    metrics = compute_metrics([make_result(drift=item) for item in drifts]).drift
    assert metrics is not None
    return metrics


def compute_retrieval(*retrievals: RetrievalCaseResult):
    metrics = compute_metrics([make_result(retrieval=item) for item in retrievals]).retrieval
    assert metrics is not None
    return metrics


def test_a_perfect_score_still_gets_a_lower_end():
    lower, upper = compute_exact_interval(20, 20)

    # 20 of 20 cannot rule out a true share of 0.86: 0.05 ** (1 / 20) = 0.8609.
    assert lower == pytest.approx(0.05 ** (1 / 20), abs=1e-6)
    assert upper == 1.0


def test_no_hits_still_gets_an_upper_end():
    lower, upper = compute_exact_interval(0, 20)

    assert lower == 0.0
    assert upper == pytest.approx(1 - 0.05 ** (1 / 20), abs=1e-6)


@pytest.mark.parametrize(
    ("hit_count", "total", "expected"),
    [
        # Reference values from scipy.stats.beta.ppf, the textbook Clopper-Pearson formula.
        (16, 21, (0.563024, 0.901156)),
        (7, 9, (0.450358, 0.958977)),
        (19, 20, (0.783894, 0.997439)),
        (1, 1, (0.05, 1.0)),
    ],
)
def test_exact_interval_matches_the_textbook_values(hit_count, total, expected):
    assert compute_exact_interval(hit_count, total) == pytest.approx(expected, abs=1e-6)


def test_a_wider_confidence_gives_a_wider_interval():
    narrow = compute_exact_interval(16, 21, confidence=0.80)
    wide = compute_exact_interval(16, 21, confidence=0.95)

    assert wide[0] < narrow[0] < 16 / 21 < narrow[1] < wide[1]


@pytest.mark.parametrize(("hit_count", "total"), [(0, 0), (3, 2), (-1, 5)])
def test_impossible_counts_are_refused(hit_count, total):
    with pytest.raises(ValueError, match="need 0 <= hits <= total"):
        compute_exact_interval(hit_count, total)


def test_exact_interval_works_for_a_large_sample():
    # math.comb(1200, 600) does not fit a float; the log form must still give the textbook value
    # (scipy.stats.beta.ppf: 0.475861, 0.524139).
    assert compute_exact_interval(600, 1200) == pytest.approx((0.475861, 0.524139), abs=1e-6)


def test_a_share_is_shown_with_its_count_and_interval():
    assert format_share(Share(7, 9)) == "7 of 9 = 0.78 (90% interval 0.45-0.96)"
    assert format_share(Share(0, 9)).startswith("0 of 9 = 0.00")


def test_a_share_of_nothing_is_not_a_zero():
    assert Share(0, 0).value is None
    assert Share(0, 0).interval is None
    assert format_share(Share(0, 0)) == "n/a"


@pytest.mark.parametrize(
    ("precision", "recall", "f1"),
    [
        (Share(1, 1), Share(1, 10), 2 * 0.1 / 1.1),
        # Nothing found, though there was something to find.
        (Share(0, 0), Share(0, 3), 0.0),
        (Share(0, 2), Share(0, 3), 0.0),
        # Nothing to find.
        (Share(0, 2), Share(0, 0), None),
        (Share(0, 0), Share(0, 0), None),
    ],
)
def test_f1_is_the_harmonic_mean(precision, recall, f1):
    assert PrecisionRecall(precision, recall).f1 == (None if f1 is None else pytest.approx(f1))


def test_extraction_counts_requirements_over_all_cases():
    metrics = compute_extraction(
        make_extraction(["REQ-001", None], ["Rule 1.", "Invented."], ungrounded_ids=("REQ-002",)),
        make_extraction(["REQ-001"], ["Rule 1."]),
    )

    assert metrics.case_count == 2
    assert metrics.requirements.precision == Share(2, 3)
    assert metrics.requirements.recall == Share(2, 3)
    assert metrics.valid_quotes == Share(2, 3)


def test_a_repeated_requirement_counts_once():
    # The same quote again, in another form, and an invented one twice.
    quotes = ["Rule 1.", "rule  1", "Invented.", "Invented."]

    metrics = compute_extraction(make_extraction(["REQ-001"], quotes))

    assert metrics.requirements.precision == Share(1, 2)
    assert metrics.requirements.recall == Share(1, 1)


def test_two_requirements_of_one_sentence_are_both_right():
    metrics = compute_extraction(
        make_extraction(["REQ-001", "REQ-002"], ["Rule 1. Rule 2.", "Rule 1. Rule 2."])
    )

    assert metrics.requirements.precision == Share(2, 2)


def test_an_extraction_that_found_nothing_has_no_precision_and_zero_recall():
    metrics = compute_extraction(make_extraction([None, None], []))

    assert metrics.requirements.precision == Share(0, 0)
    assert metrics.requirements.recall == Share(0, 2)
    assert metrics.requirements.f1 == 0.0
    assert metrics.valid_quotes == Share(0, 0)


def test_drift_counts_the_gaps_found_and_the_false_alarms():
    metrics = compute_drift(
        make_drift(
            (("MISSING",), "MISSING"),
            # A mixed-up alarm still reports the gap.
            (("CONTRADICTED",), "MISSING"),
            (("MISSING",), "DONE"),
            (("DONE",), "CONTRADICTED"),
            (("DONE",), "DONE"),
        )
    )

    assert metrics.drift.precision == Share(2, 3)
    assert metrics.drift.recall == Share(2, 3)
    assert metrics.right_statuses == Share(2, 5)
    assert metrics.by_status["MISSING"] == PrecisionRecall(Share(1, 2), Share(1, 2))
    assert metrics.by_status["CONTRADICTED"] == PrecisionRecall(Share(0, 1), Share(0, 1))
    assert metrics.by_status["DONE"] == PrecisionRecall(Share(1, 2), Share(1, 2))
    # Never expected and never given.
    assert metrics.by_status["NOT_VERIFIED"] == PrecisionRecall(Share(0, 0), Share(0, 0))
    assert "NOT_IN_THIS_PR" not in metrics.by_status


def test_a_requirement_with_several_accepted_statuses_is_in_no_recall_by_status():
    anything_but_done: tuple[Status, ...] = ("MISSING", "CONTRADICTED", "NEEDS_DECISION")

    metrics = compute_drift(
        make_drift((anything_but_done, "NEEDS_DECISION"), (anything_but_done, "MISSING"))
    )

    # Both answers tell the team about the gap; only one is an alarm.
    assert metrics.drift == PrecisionRecall(Share(1, 1), Share(2, 2))
    assert metrics.by_status["NEEDS_DECISION"] == PrecisionRecall(Share(1, 1), Share(0, 0))
    assert metrics.by_status["MISSING"] == PrecisionRecall(Share(1, 1), Share(0, 0))


def test_missing_in_place_of_not_verified_is_a_false_alarm():
    metrics = compute_drift(make_drift((("NOT_VERIFIED",), "MISSING")))

    assert metrics.drift == PrecisionRecall(Share(0, 1), Share(0, 0))
    assert metrics.by_status["NOT_VERIFIED"].recall == Share(0, 1)


def test_an_unusable_answer_lowers_recall_and_leaves_precision():
    metrics = compute_drift(
        make_drift((("MISSING",), None), (("DONE",), None), is_behaviour_right=False)
    )

    assert metrics.drift == PrecisionRecall(Share(0, 0), Share(0, 1))
    assert metrics.right_statuses == Share(0, 2)
    assert metrics.right_undocumented_behaviour == Share(0, 1)


def test_undocumented_behaviour_that_is_not_judged_is_left_out():
    right, wrong, not_judged = (
        make_drift((("DONE",), "DONE"), is_behaviour_right=is_right)
        for is_right in (True, False, None)
    )

    metrics = compute_drift(right, wrong, not_judged)

    assert metrics.right_undocumented_behaviour == Share(1, 2)


def test_retrieval_uses_the_first_right_chunk_and_asks_for_all_parts_apart():
    metrics = compute_retrieval(
        # One part at the last place of the top 5, two parts of which one is deep, one not found.
        make_retrieval([5], [2, 11], unlabelled_count=2),
        make_retrieval([None], [None, 1], unlabelled_count=1),
    )

    assert metrics.recall_at == {5: Share(3, 4), 10: Share(3, 4), 20: Share(3, 4)}
    assert metrics.mrr == pytest.approx((1 / 5 + 1 / 2 + 0 + 1) / 4)
    assert metrics.all_parts_at == {5: Share(0, 2), 10: Share(0, 2), 20: Share(1, 2)}
    assert metrics.unlabelled_count == 3


@pytest.mark.parametrize(("place", "hits"), [(5, [1, 1, 1]), (6, [0, 1, 1]), (21, [0, 0, 0])])
def test_the_cutoff_itself_is_inside_the_top(place, hits):
    metrics = compute_retrieval(make_retrieval([place]))

    assert [share.hit_count for share in metrics.recall_at.values()] == hits


def test_a_pull_request_with_at_most_k_chunks_is_left_out_of_recall_at_k():
    # Five chunks: any search puts the right one into the top 5.
    small = make_retrieval([5], [1, 5], chunk_count=5)
    larger = make_retrieval([1], chunk_count=6)

    metrics = compute_metrics([make_result(retrieval=item) for item in (small, larger)])

    assert metrics.retrieval is not None
    assert metrics.retrieval.recall_at == {5: Share(1, 1), 10: Share(0, 0), 20: Share(0, 0)}
    assert metrics.retrieval.all_parts_at[5] == Share(0, 0)
    assert metrics.retrieval.small_pull_request_count_at == {5: 2, 10: 3, 20: 3}
    # The place itself still says something about the order.
    assert metrics.retrieval.mrr == pytest.approx((1 / 5 + 1 + 1) / 3)
    lines = describe_metrics(metrics)
    assert lines[1] == "retrieval, recall@10: n/a; 3 left out: at most 10 chunks to choose from"


def test_retrieval_without_labelled_requirements_is_undefined():
    metrics = compute_retrieval(make_retrieval(unlabelled_count=4))

    assert metrics.recall_at[5] == Share(0, 0)
    assert metrics.mrr is None
    assert metrics.unlabelled_count == 4


def test_a_case_that_was_not_run_is_named_and_in_no_number():
    failed = make_result("case2", outcome="error", error="LLMProviderError: provider down")

    metrics = compute_metrics([make_result(drift=make_drift((("DONE",), "DONE"))), failed])

    assert metrics.drift is not None
    assert metrics.drift.case_count == 1
    assert metrics.failed_case_ids == ["case2"]
    assert describe_metrics(metrics)[-1] == "not run, in no number: case2"


def test_no_results_give_no_levels():
    metrics = compute_metrics([])

    assert (metrics.extraction, metrics.drift, metrics.retrieval) == (None, None, None)
    assert describe_metrics(metrics) == []


def test_the_text_names_every_level_and_shows_undefined_numbers_as_n_a():
    lines = describe_metrics(
        compute_metrics(
            [
                make_result(extraction=make_extraction(["REQ-001"], ["Rule 1."])),
                make_result(drift=make_drift((("DONE",), "DONE"))),
                make_result(retrieval=make_retrieval([1])),
            ]
        )
    )

    assert lines[0].startswith("extraction: precision 1 of 1 = 1.00 (90% interval 0.05-1.00)")
    assert "drift: precision n/a, recall n/a, F1 n/a" in lines
    assert "drift, MISSING: precision n/a, recall n/a, F1 n/a" in lines
    assert "retrieval, MRR: 1.00" in lines
    assert "retrieval, all parts in the top 5: n/a" in lines


def make_ledger_entry(cost_usd: float | None) -> LedgerEntry:
    return LedgerEntry(
        timestamp="2026-12-23T12:00:00+00:00",
        run_id="run-1",
        tenant_id="local",
        provider="ollama",
        model="fake-model",
        model_version=None,
        prompt_name="check_pr",
        prompt_version="v4",
        input_hash="0" * 64,
        input_tokens=600,
        output_tokens=150,
        cache_read_input_tokens=None,
        cache_write_input_tokens=None,
        duration_ms=1700,
        cost_usd=cost_usd,
        stop_reason="stop",
        ok=True,
        error_type=None,
    )


@pytest.mark.parametrize(
    ("cost_usd", "text"),
    [
        (0.0006, "1200 + 300 tokens, $0.0012, 3.4 s"),
        (None, "1200 + 300 tokens, n/a, 3.4 s"),
    ],
)
def test_the_cost_of_a_case_is_the_sum_of_its_calls(cost_usd, text):
    result = make_result(ledger_entries=[make_ledger_entry(cost_usd)] * 2)

    assert format_case_cost(sum_case_cost(result)) == text


def test_a_cached_case_has_no_cost():
    assert format_case_cost(sum_case_cost(make_result())) == "no calls"
