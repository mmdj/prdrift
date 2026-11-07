"""HTTP API: the same PR check as `prdrift check`, for a dashboard or another service (PRD M2).

Usage:
    uv run --env-file .env uvicorn prdrift.entrypoints.api.app:app
    then open http://127.0.0.1:8000/docs

This module only builds the app: the routes live in one module per topic (health.py, checks.py,
webhooks.py), and what they need from outside comes from dependencies.py.

Requests carry text only: the requirements and the diff themselves, never a file path or a
repository path. A path in a request would let a caller read any file the server can read (path
traversal), so the server never opens a file named by a request.

There is no authentication yet (PRD F-27, milestone M6): anyone who reaches the port spends the
server's LLM money. Run it on 127.0.0.1 only (uvicorn's default), never with --host 0.0.0.0.
The GitHub webhook route is the exception: GitHub signs every delivery with a shared secret.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from prdrift import config
from prdrift.adapters.llm.factory import make_llm_client
from prdrift.entrypoints.api import checks, health, webhooks
from prdrift.entrypoints.api.dependencies import get_settings
from prdrift.entrypoints.api.health import PRDRIFT_VERSION


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Configure logging and check the server's LLM settings once, when the server starts."""
    config.configure_logging()
    # Fail fast (ADR-0012): building the default client checks the provider name, the timeout
    # and the API key, with no network call. A typo in .env stops the server here, instead of
    # turning every request into a 500.
    make_llm_client(get_settings().llm_provider)
    yield


app = FastAPI(title="PRDrift", version=PRDRIFT_VERSION, lifespan=lifespan)
app.include_router(health.router)
app.include_router(checks.router)
app.include_router(webhooks.router)
