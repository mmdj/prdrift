"""The states of a webhook delivery in the delivery log, shared by the file and the table version.

A delivery is "received" while its run works, then "done" or "failed". Only a "done" delivery,
or one received a moment ago, is a duplicate: a run that crashed with the server leaves its row
"received", and once its time is older than STALE_DELIVERY_AFTER a redelivery may claim it and
run again. A live run keeps its row fresh (DELIVERY_HEARTBEAT), so only a dead run goes stale.
"""

from datetime import timedelta
from typing import Literal

DeliveryStatus = Literal["received", "done", "failed"]
FinishedDeliveryStatus = Literal["done", "failed"]

# A run that is alive refreshes the time of its "received" row every DELIVERY_HEARTBEAT, also
# while it waits for a lock (a run may wait up to 30 minutes for an earlier run of its PR or
# document, ADR-0019). So a row 15 minutes old has missed several refreshes: its run died with the
# server, and a redelivery may run it again.
STALE_DELIVERY_AFTER = timedelta(minutes=15)
DELIVERY_HEARTBEAT = timedelta(minutes=5)
