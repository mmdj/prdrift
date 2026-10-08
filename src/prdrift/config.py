"""Project settings: the one place to change the LLM model or the run mode."""

import logging
import os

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

# Model for every LLM call: keep exactly one line uncommented.
LLM_MODEL = "gemma4:cloud"  # cloud, fast, week-2 winner
# LLM_MODEL = "gpt-oss:20b-cloud"  # cloud, reasons before answering: slower, more tokens
# LLM_MODEL = "granite4.2:8b"  # local CPU, very slow
# LLM_MODEL = "granite4.2:3b"  # local CPU, weakest


def configure_logging() -> None:
    """Send log lines to stderr; verbose only for our own 'prdrift' package, not for libraries."""
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("prdrift").setLevel(LOG_LEVEL)
    # A module started with "python -m" is named "__main__", not "prdrift....", so its logger
    # needs the same level, or its INFO lines are lost.
    logging.getLogger("__main__").setLevel(LOG_LEVEL)
