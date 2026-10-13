"""Project settings: the run mode and the LLM provider, both read from the environment."""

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

# LLM provider for the command-line entry points. Each provider's default model and URL live in
# adapters/llm/factory.py; a test checks that both lists name the same providers.
LLM_PROVIDERS = ("ollama", "ollama-openai", "groq")
LLM_PROVIDER = os.environ.get("PRDRIFT_LLM_PROVIDER", "ollama")
if LLM_PROVIDER not in LLM_PROVIDERS:
    # Fail fast, same as PRDRIFT_ENV: a typo must not fall back to another provider.
    raise ValueError(
        f"PRDRIFT_LLM_PROVIDER must be one of {', '.join(LLM_PROVIDERS)}, got {LLM_PROVIDER!r}"
    )


def configure_logging() -> None:
    """Send log lines to stderr; verbose only for our own 'prdrift' package, not for libraries."""
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("prdrift").setLevel(LOG_LEVEL)
    # A module started with "python -m" is named "__main__", not "prdrift....", so its logger
    # needs the same level, or its INFO lines are lost.
    logging.getLogger("__main__").setLevel(LOG_LEVEL)
