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

# Repo root: this file is src/prdrift/, so go up 2 more folders.
REPO_ROOT = Path(__file__).parents[2]
# Generated data (snapshots, requirements, the LLM ledger), git-ignored. It lives here, not in a
# storage adapter, because both application and adapters need it and both may import config.
# Tests pass their own folder (pytest's tmp_path).
DATA_DIR = REPO_ROOT / "data"


def configure_logging() -> None:
    """Send log lines to stderr; verbose only for our own 'prdrift' package, not for libraries."""
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("prdrift").setLevel(LOG_LEVEL)
    # A module started with "python -m" is named "__main__", not "prdrift....", so its logger
    # needs the same level, or its INFO lines are lost.
    logging.getLogger("__main__").setLevel(LOG_LEVEL)
