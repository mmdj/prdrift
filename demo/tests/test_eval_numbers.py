"""The numbers of the page come from the committed eval reports."""

from pathlib import Path

import pytest

from demo.eval_numbers import (
    REPORTS_FOLDER,
    EvalNumbers,
    Share,
    find_best_value,
    is_clearly_different,
    load_newest_numbers,
    parse_report,
)

LISTED_MODEL = "@cf/openai/gpt-oss-120b"
RUN_NAME = "20261201T000000Z_a"

REPORT = """\
# Eval report: {provider}, {model}

- Cases: 21
| Level | Cases | Precision | Recall | F1 |
| extraction | 6 | 37 of 40 = 0.93 (0.82-0.98) | 36 of 37 = 0.97 (0.88-1.00) | 0.96 |
| drift | 15 | 20 of 20 = 1.00 (0.86-1.00) | {right} of 21 = 0.95 (0.79-1.00) | 0.98 |

- False alarms per PR where everything is done and nothing is added: 2.50 (5 in 2 PRs)
- Right yes or no on undocumented behaviour: 6 of 15 = 0.40 (0.19-0.64)

| Level | Cases with calls | Tokens in / out | Total $ | Median $ | Median s | p95 s |
| drift | 15 | 20452 / 16672 | {total} | {median} | 11.5 | 38.3 |
"""


def make_report(
    right: int = 19, total: str = "n/a", median: str = "n/a", model: str = LISTED_MODEL
) -> str:
    return REPORT.format(
        provider="cloudflare", model=model, right=right, total=total, median=median
    )


def test_every_committed_report_can_be_read():
    report_paths = list(REPORTS_FOLDER.glob("*.md"))

    assert report_paths
    for path in report_paths:
        parse_report(path.read_text(encoding="utf-8"), path.stem)


def test_price_is_the_bill_or_the_list_price_of_one_pull_request():
    billed = parse_report(make_report(total="$0.2700", median="$0.0175"), RUN_NAME)
    listed = parse_report(make_report(), RUN_NAME)

    assert billed.cost_usd == pytest.approx(0.27 / 15)
    assert listed.cost_usd == pytest.approx((20452 * 0.35 + 16672 * 0.75) / 1_000_000 / 15)


def make_numbers(model: str, right: int, cost_usd: float) -> EvalNumbers:
    """Return a model with the same number of right answers out of 100 on every question."""
    share = Share(right=right, total=100, low=0, high=1)
    return EvalNumbers(
        model=model,
        run_name=RUN_NAME,
        case_count=100,
        right_requirements=share,
        found_gaps=share,
        extra_behaviour=share,
        false_alarm_count=0,
        correct_pull_request_count=1,
        cost_usd=cost_usd,
        median_seconds=1,
    )


def test_best_value_is_the_cheapest_model_close_to_the_best_quality():
    best = make_numbers("best", 98, 0.02)
    close = make_numbers("close", 94, 0.001)
    cheap_and_bad = make_numbers("cheap", 74, 0.0001)

    assert find_best_value([best, close, cheap_and_bad]) is close
    assert find_best_value([best, cheap_and_bad]) is best


def test_model_without_a_known_price_is_refused():
    with pytest.raises(ValueError, match="price of new-model is not known"):
        parse_report(make_report(model="new-model"), RUN_NAME)


def test_every_number_comes_from_its_own_line():
    numbers = parse_report(make_report(), RUN_NAME)

    assert numbers.case_count == 21
    assert numbers.found_gaps == Share(right=19, total=21, low=0.79, high=1.0)
    assert numbers.right_requirements == Share(right=37, total=40, low=0.82, high=0.98)
    assert numbers.extra_behaviour == Share(right=6, total=15, low=0.19, high=0.64)
    assert (numbers.false_alarm_count, numbers.correct_pull_request_count) == (5, 2)
    assert numbers.median_seconds == 11.5


def make_interval(low: float, high: float) -> Share:
    return Share(right=1, total=2, low=low, high=high)


def test_false_alarms_are_read_when_a_pull_request_was_left_out():
    report = make_report().replace(
        "2.50 (5 in 2 PRs)", "0.00 (0 in 1 PRs); left out for an unusable answer: 1"
    )

    assert parse_report(report, RUN_NAME).correct_pull_request_count == 1


def test_difference_is_real_only_when_the_intervals_do_not_overlap():
    low_share, high_share = make_interval(0.19, 0.64), make_interval(0.72, 1.0)

    assert is_clearly_different([low_share, high_share])
    assert not is_clearly_different([low_share, make_interval(0.64, 0.9)])
    assert not is_clearly_different([low_share])


def test_report_without_a_number_is_refused():
    with pytest.raises(ValueError, match="lacks one of the numbers"):
        parse_report(make_report().replace("Right yes or no", "Yes or no"), RUN_NAME)


def test_newest_report_of_a_model_wins_and_a_broken_one_is_skipped(tmp_path: Path):
    (tmp_path / "20261201T000000Z_a.md").write_text(make_report(right=17), encoding="utf-8")
    (tmp_path / "20261202T000000Z_a.md").write_text(make_report(right=18), encoding="utf-8")
    (tmp_path / "20261203T000000Z_a.md").write_text("half a rep", encoding="utf-8")

    numbers_by_model = load_newest_numbers(tmp_path)

    assert numbers_by_model[LISTED_MODEL].found_gaps.right == 18
    assert numbers_by_model[LISTED_MODEL].run_name == "20261202T000000Z_a"


def test_no_reports_give_no_numbers(tmp_path: Path):
    assert load_newest_numbers(tmp_path / "missing") == {}
