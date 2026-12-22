"""Events of the library: one module announces, others react."""

HANDLERS = {}


def on(event_name):
    def register(handler):
        HANDLERS.setdefault(event_name, []).append(handler)
        return handler

    return register


def announce(event_name, reader_id):
    for handler in HANDLERS.get(event_name, []):
        handler(reader_id)
