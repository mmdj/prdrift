"""The one storage error the application handles itself: a record a paid run can live without.

A ledger line and an exact-cache entry are written after the LLM call is paid. If such a write
fails, the run must still publish its answer, or the next run would pay again. Each storage adapter
turns its own failure (OSError for files, SQLAlchemyError for Postgres) into StorageWriteError, so
application/ can catch it without knowing which storage is behind the port.
"""


class StorageWriteError(Exception):
    """A storage could not write a ledger line or a cache entry; the cause is chained to it."""
