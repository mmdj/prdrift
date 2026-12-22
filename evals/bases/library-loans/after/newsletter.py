"""The monthly newsletter."""

import events

SUBSCRIBERS = set()


@events.on("reader_added")
def subscribe(reader_id):
    SUBSCRIBERS.add(reader_id)


@events.on("reader_deleted")
def unsubscribe_deleted_reader(reader_id):
    SUBSCRIBERS.discard(reader_id)
