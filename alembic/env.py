"""Alembic runs this file for every command: it says which database and which schema to use.

Run from the repository root with the .env settings, for example:
    uv run --env-file .env alembic upgrade head
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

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


def run_migrations_offline() -> None:
    """Print the SQL of the migrations instead of running it ("alembic upgrade head --sql")."""
    context.configure(
        url=read_database_url(),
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
        read_database_url(),
        poolclass=pool.NullPool,
        connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
    )
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
