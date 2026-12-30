"""The limits of the live check: every visitor of the public page is a stranger.

Every call costs real money. A restart of the server forgets the calls it counted, so the last stop is
the spending limit of the page's own API key.
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

MAX_PRD_CHARACTERS = 3_000
MAX_REQUIREMENT_CHARACTERS = 250
MAX_REQUIREMENT_COUNT = 12
MAX_DIFF_CHARACTERS = 6_000

MAX_CALLS_PER_VISIT = 10
MAX_CALLS_PER_DAY = 60
MAX_USD_PER_DAY = 0.10
DAY_SECONDS = 24 * 60 * 60
# The highest price of a call: 10,000 tokens for the longest allowed texts (an estimate) and the
# longest answer the client accepts, 16,000 tokens, at the price of Claude Haiku 5.5. It covers one
# request: the SDK repeats a timed-out one once, so in the worst case a call takes twice as much.
MAX_USD_PER_CALL = 0.009


class LimitReachedError(Exception):
    """No live check now; the message is written for the visitor."""


@dataclass
class ReservedCall:
    """One model call of the last 24 hours."""

    started_at: float
    usd: float


class DailyLimits:
    """Counts the calls of all visitors in the last 24 hours; one object for the whole server.

    A restart of the server forgets the calls.
    """

    def __init__(self, get_time: Callable[[], float] = time.monotonic) -> None:
        self.get_time = get_time
        self.lock = threading.Lock()
        self.calls: list[ReservedCall] = []

    def reserve_call(self) -> ReservedCall:
        """Take a place for one call at its highest price; raise LimitReachedError when full.

        The place is taken before the call, so two visitors cannot both get the last one.
        """
        with self.lock:
            if self._count_free_places() == 0:
                raise LimitReachedError("Today's live checks are used up. Come back tomorrow.")
            call = ReservedCall(started_at=self.get_time(), usd=MAX_USD_PER_CALL)
            self.calls.append(call)
            return call

    def count_calls_left(self) -> int:
        """Return how many calls all visitors together can still make now."""
        with self.lock:
            return self._count_free_places()

    def _count_free_places(self) -> int:
        """Forget the calls older than a day and count the free places; the caller holds the lock."""
        now = self.get_time()
        self.calls = [call for call in self.calls if now - call.started_at < DAY_SECONDS]
        used_usd = sum(call.usd for call in self.calls)
        if used_usd + MAX_USD_PER_CALL > MAX_USD_PER_DAY:
            return 0
        return MAX_CALLS_PER_DAY - len(self.calls)

    def set_real_price(self, call: ReservedCall, usd: float) -> None:
        """Replace the highest price of the call with what it really took."""
        with self.lock:
            call.usd = usd


# The one counter of all visitors. A plain module object on purpose, not st.cache_resource: Streamlit
# clears that cache for everybody when any browser sends it a "clear_cache" message.
DAILY_LIMITS = DailyLimits()
