"""The states of a webhook delivery in the delivery log, shared by the file and the table version.

A delivery is "received" while its run works, then "done" or "failed". Only a "done" delivery,
or one received a moment ago, is a duplicate: a run that crashed with the server leaves its row
"received", and after STALE_DELIVERY_AFTER a redelivery may claim it and run again.
"""

from datetime import timedelta
from typing import Literal

DeliveryStatus = Literal["received", "done", "failed"]
FinishedDeliveryStatus = Literal["done", "failed"]

# A check takes a few minutes at most, so a run still "received" after 15 minutes has died with
# its server. If a slow run is still alive, the second run waits for its PR lock (ADR-0019) and
# then finds the result in the exact cache, so it costs no second LLM call.
STALE_DELIVERY_AFTER = timedelta(minutes=15)
