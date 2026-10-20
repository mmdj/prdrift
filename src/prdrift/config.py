"""Project settings: the run mode, the LLM provider and the data folder, read from the environment."""

import logging
import os
from pathlib import Path

# Run mode comes from the environment (twelve-factor, AP-10).
# "development" logs time and tokens for every LLM call; "production" logs only warnings.
# Production deployments must set PRDRIFT_ENV=production explicitly.
RUN_MODE = os.environ.get("PRDRIFT_ENV", "development")
if RUN_MODE not in ("development", "production"):
    # Fail fast: a typo like "prod" must not silently switch modes.
    raise ValueError(f"PRDRIFT_ENV must be 'development' or 'production', got {RUN_MODE!r}")

if RUN_MODE == "development":
    LOG_LEVEL = "DEBUG"
else:
    LOG_LEVEL = "WARNING"

# LLM provider for the command-line entry points. Not checked here: the provider list lives in
# adapters/llm/factory.py, and make_llm_client() rejects an unknown name before any LLM call.
# Checking at import time would break every program that imports config and never uses this
# value (a test, or an eval started with its own --provider).
LLM_PROVIDER = os.environ.get("PRDRIFT_LLM_PROVIDER", "ollama")

# Longest wait for one LLM request, in seconds. Without a limit a slow provider hangs the program:
# on 2026-10-19 one Ollama Cloud call took 4 min 17 s. The limit must still fit the longest normal
# call, which is extracting requirements from a real PRD: on 2026-10-19 a 27 KB PRD took 46.5 s on
# gemma4:cloud (79 requirements, 7546 output tokens), and Opus writes about 87 tokens per second,
# so the same document needs 90 s or more there. 300 s leaves room for a larger PRD; a PR check
# normally takes 1-8 s, so the limit only decides how long we wait for a call that hangs.
# Kept as text here and checked by read_llm_timeout_seconds() before the first LLM call
# (ADR-0013), for the same reason as LLM_PROVIDER: a typo must not break programs that never
# call a model.
DEFAULT_LLM_TIMEOUT_SECONDS = 300.0
# Longest wait to open the connection, part of every timeout above. A server that is down or not
# reachable fails in these 10 s instead of the full LLM timeout; a working server connects in well
# under a second. Adapters use the smaller of this and the LLM timeout. Not in .env: no case for
# changing it yet.
LLM_CONNECT_TIMEOUT_SECONDS = 10.0
LLM_TIMEOUT_SECONDS_TEXT = os.environ.get(
    "PRDRIFT_LLM_TIMEOUT_SECONDS", str(DEFAULT_LLM_TIMEOUT_SECONDS)
)

# Repo root: this file is src/prdrift/, so go up 2 more folders.
REPO_ROOT = Path(__file__).parents[2]
# Generated data (snapshots, requirements, the LLM ledger), git-ignored. It lives here, not in a
# storage adapter, because both application and adapters need it and both may import config.
# Tests pass their own folder (pytest's tmp_path).
DATA_DIR = REPO_ROOT / "data"


def read_llm_timeout_seconds() -> float:
    """Return PRDRIFT_LLM_TIMEOUT_SECONDS as a positive number; fail fast on any other value."""
    try:
        timeout_seconds = float(LLM_TIMEOUT_SECONDS_TEXT)
    except ValueError:
        timeout_seconds = 0.0
    # "not > 0" also rejects "nan", which compares False with everything.
    if not timeout_seconds > 0:
        raise ValueError(
            "PRDRIFT_LLM_TIMEOUT_SECONDS must be a number of seconds above 0, "
            f"got {LLM_TIMEOUT_SECONDS_TEXT!r}"
        )
    return timeout_seconds


def configure_logging() -> None:
    """Send log lines to stderr; verbose only for our own 'prdrift' package, not for libraries."""
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("prdrift").setLevel(LOG_LEVEL)
    # A module started with "python -m" is named "__main__", not "prdrift....", so its logger
    # needs the same level, or its INFO lines are lost.
    logging.getLogger("__main__").setLevel(LOG_LEVEL)
