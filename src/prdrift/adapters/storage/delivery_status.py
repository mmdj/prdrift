"""The states of a webhook delivery in the delivery log, shared by the file and the table version.

A delivery is "received" while its run works, then "done" or "failed". Only a "done" delivery,
or one received a moment ago, is a duplicate: a run that crashed with the server leaves its row
"received", and after STALE_DELIVERY_AFTER a redelivery may claim it and run again.
"""

from datetime import timedelta
from typing import Literal

DeliveryStatus = Literal["received", "done", "failed"]
FinishedDeliveryStatus = Literal["done", "failed"]

# A check works a few minutes at most, so a run still "received" after 15 minutes has most likely
# died with its server. It may also be alive and waiting: a run can wait up to MAX_LOCK_WAIT_SECONDS
# for an earlier run of its PR (ADR-0019). Then the repeat waits for the same lock and finds the
# result in the exact cache, so it costs no second LLM call.
STALE_DELIVERY_AFTER = timedelta(minutes=15)
