"""The limits protect our money from every visitor together."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from demo.limits import (
    DAY_SECONDS,
    MAX_CALLS_PER_DAY,
    MAX_USD_PER_CALL,
    MAX_USD_PER_DAY,
    DailyLimits,
    LimitReachedError,
)
from demo.live_check import LIVE_MODEL
from prdrift.adapters.llm.anthropic_client import MAX_ANSWER_TOKENS
from prdrift.domain.cost import compute_cost_usd


def test_day_ends_at_the_call_limit_and_starts_again_after_24_hours():
    now = [0.0]
    limits = DailyLimits(get_time=lambda: now[0])
    for _ in range(MAX_CALLS_PER_DAY):
        limits.set_real_price(limits.reserve_call(), 0)

    now[0] = DAY_SECONDS - 1
    with pytest.raises(LimitReachedError):
        limits.reserve_call()

    now[0] = DAY_SECONDS
    limits.reserve_call()


def test_expensive_calls_end_the_day_before_the_dollar_limit_is_passed():
    limits = DailyLimits()
    limits.set_real_price(limits.reserve_call(), MAX_USD_PER_DAY - MAX_USD_PER_CALL)

    limits.reserve_call()

    with pytest.raises(LimitReachedError):
        limits.reserve_call()


def test_highest_price_of_a_call_covers_the_longest_answer():
    price = compute_cost_usd("anthropic", LIVE_MODEL, 10_000, MAX_ANSWER_TOKENS)

    assert price == pytest.approx(MAX_USD_PER_CALL)


def test_visitors_at_the_same_moment_cannot_share_the_last_place():
    limits = DailyLimits()
    free_places = int(MAX_USD_PER_DAY // MAX_USD_PER_CALL)

    def try_to_reserve(_: int) -> bool:
        try:
            limits.reserve_call()
        except LimitReachedError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(try_to_reserve, range(200)))

    assert sum(results) == free_places


def test_calls_left_go_down_and_end_with_the_money():
    limits = DailyLimits()
    assert limits.count_calls_left() == MAX_CALLS_PER_DAY

    call = limits.reserve_call()
    assert limits.count_calls_left() == MAX_CALLS_PER_DAY - 1

    limits.set_real_price(call, MAX_USD_PER_DAY)
    assert limits.count_calls_left() == 0
