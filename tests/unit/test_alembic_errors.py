"""Expected errors of the alembic command give one "FAILED:" line, not a stack (ADR-0012).

No database is needed: a missing URL fails before any connection, and the closed port 1 on this
machine stands for a stopped container.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.util import CommandError

from prdrift import config

REPOSITORY_ROOT = Path(__file__).parents[2]
ALEMBIC_DIR = REPOSITORY_ROOT / "alembic"
# Nothing listens on port 1. Linux refuses at once; on Windows psycopg waits for the whole
# 10-second connect timeout, the same wait a user sees with a stopped container.
CLOSED_PORT_URL = "postgresql+psycopg://prdrift:not-the-password@127.0.0.1:1/prdrift"


def make_alembic_config() -> Config:
    """Return an Alembic config without alembic.ini, whose logging setup would replace pytest's."""
    alembic_config = Config()
    alembic_config.set_main_option("script_location", str(ALEMBIC_DIR))
    return alembic_config


def test_upgrade_without_the_url_fails_with_one_message(monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", None)

    with pytest.raises(CommandError, match="PRDRIFT_DATABASE_URL is not set") as error_info:
        command.upgrade(make_alembic_config(), "head")

    # "from None": the ValueError is not chained, so the CLI has no second stack to print.
    assert error_info.value.__cause__ is None
    assert error_info.value.__suppress_context__ is True


def test_offline_sql_without_the_url_fails_with_one_message(monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", None)

    with pytest.raises(CommandError, match="PRDRIFT_DATABASE_URL is not set"):
        command.upgrade(make_alembic_config(), "head", sql=True)


def test_url_with_the_placeholder_fails_with_one_message(monkeypatch):
    url_with_placeholder = (
        f"postgresql+psycopg://prdrift:{config.DATABASE_PASSWORD_PLACEHOLDER}@127.0.0.1/prdrift"
    )
    monkeypatch.setattr(config, "DATABASE_URL", url_with_placeholder)

    with pytest.raises(CommandError, match="still contains"):
        command.upgrade(make_alembic_config(), "head")


def test_stopped_database_fails_with_one_message_without_the_password(monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", CLOSED_PORT_URL)

    with pytest.raises(CommandError, match="cannot connect to the database") as error_info:
        command.current(make_alembic_config())

    message = str(error_info.value)
    assert "docker start prdrift-db" in message
    assert "not-the-password" not in message
    assert "127.0.0.1" not in message
    assert error_info.value.__suppress_context__ is True


def test_cli_without_the_url_prints_failed_and_no_traceback():
    # A child process, so the module-level config reads an environment without the URL.
    child_environment = {
        name: value for name, value in os.environ.items() if name != "PRDRIFT_DATABASE_URL"
    }

    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=REPOSITORY_ROOT,
        env=child_environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert "FAILED: PRDRIFT_DATABASE_URL is not set" in output
    assert "Traceback" not in output
