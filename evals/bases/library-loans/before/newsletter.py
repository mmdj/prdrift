"""The monthly newsletter."""

import events

SUBSCRIBERS = set()


@events.on("reader_added")
def subscribe(reader_id):
    SUBSCRIBERS.add(reader_id)
