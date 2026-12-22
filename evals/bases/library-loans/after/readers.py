"""Reader accounts."""

import events

READERS = {}


def add_reader(reader_id, name):
    READERS[reader_id] = name
    events.announce("reader_added", reader_id)


def delete_reader(reader_id):
    del READERS[reader_id]
    events.announce("reader_deleted", reader_id)
