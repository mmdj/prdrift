"""Project settings: the one place to change the model or the run mode."""

import os

# "development" prints timing and tokens for every LLM call; "production" stays quiet.
# Production deployments must set PRDRIFT_ENV=production explicitly (twelve-factor, AP-10).
ENV = os.environ.get("PRDRIFT_ENV", "development")
IS_DEV = ENV == "development"

# Model for every LLM call: keep exactly one line uncommented.
MODEL = "gemma4:cloud"  # cloud, fast, week-2 winner
# MODEL = "gpt-oss:20b-cloud"  # cloud, reasons before answering: slower, more tokens
# MODEL = "granite4.2:8b"  # local CPU, very slow
# MODEL = "granite4.2:3b"  # local CPU, weakest
