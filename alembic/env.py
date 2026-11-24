"""Alembic runs this file for every command: it says which database and which schema to use.

Run from the repository root with the .env settings, for example:
    uv run --env-file .env alembic upgrade head
"""

from logging.config import fileConfig

from alembic import context
from alembic.util import CommandError
from sqlalchemy import create_engine, pool
from sqlalchemy.exc import OperationalError

from prdrift.adapters.storage.postgres import Base
from prdrift.config import read_database_url

alembic_config = context.config

# Logging settings come from the [loggers] sections of alembic.ini.
if alembic_config.config_file_name is not None:
    fileConfig(alembic_config.config_file_name)

# The schema that "alembic revision --autogenerate" compares with the database.
target_metadata = Base.metadata
# How long a command waits for the database to answer before it fails with an error.
CONNECT_TIMEOUT_SECONDS = 10


def read_url_or_fail() -> str:
    """Return the database URL, or stop with one "FAILED:" line when it is missing."""
    # The Alembic CLI prints a CommandError as one line and exits with a non-zero code; any other
    # exception is printed with its whole stack, and the useful message comes last.
    # "from None" drops the chained ValueError, so no second stack is printed.
    try:
        return read_database_url()
    except ValueError as error:
        raise CommandError(str(error)) from None


def describe_connect_error(error: OperationalError) -> str:
    """Say in one line why the connection failed, without the URL or the password."""
    # Our own text only: the driver's message names the host and the user. A database that
    # answered and said no (wrong password, no such database) puts its "FATAL:" reply into the
    # message; a stopped container, a closed port or a timeout has no reply from the server.
    is_refused_by_server = "FATAL:" in str(error.orig)
    if is_refused_by_server:
        return (
            "the database in PRDRIFT_DATABASE_URL refused the connection: "
            "check the user, the password and the database name"
        )
    return (
        "cannot connect to the database in PRDRIFT_DATABASE_URL within "
        f"{CONNECT_TIMEOUT_SECONDS} s: is the container running (docker start prdrift-db)?"
    )


def run_migrations_offline() -> None:
    """Print the SQL of the migrations instead of running it ("alembic upgrade head --sql")."""
    context.configure(
        url=read_url_or_fail(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Connect to the database and run the migrations, all in one transaction."""
    # The URL goes straight to SQLAlchemy, not through alembic.ini: the ini parser would read a
    # "%" in the password as the start of a variable. NullPool: one short-lived connection.
    # connect_timeout: without it psycopg on Windows waits forever for a stopped container.
    engine = create_engine(
        read_url_or_fail(),
        poolclass=pool.NullPool,
        connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
    )
    # Only the connect step is caught: a real SQL error inside a migration must keep its stack.
    try:
        connection = engine.connect()
    except OperationalError as error:
        raise CommandError(describe_connect_error(error)) from None
    with connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
