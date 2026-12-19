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
from prdrift.adapters.retrieval.factory import (
    check_code_search_settings,
    check_embedder_settings,
)
from prdrift.adapters.storage.factory import make_delivery_log
from prdrift.entrypoints.api import checks, health, webhooks
from prdrift.entrypoints.api.dependencies import get_settings, get_snapshot_store
from prdrift.entrypoints.api.health import PRDRIFT_VERSION


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Configure logging and check the LLM, storage, Jira and embedder settings once, at start."""
    config.configure_logging()
    settings = get_settings()
    # Fail fast (ADR-0012): building the default client checks the provider name, the timeout
    # and the API key, with no network call. A typo in .env stops the server here, instead of
    # turning every request into a 500.
    make_llm_client(settings.llm_provider)
    # The same for the storage: PRDRIFT_STORAGE=postgres without PRDRIFT_DATABASE_URL stops the
    # server here. The store is kept (lru_cache), so the first delivery reuses it; its engine
    # connects only on the first query.
    get_snapshot_store(settings.storage, settings.data_dir)
    # Jira is optional, but one or two of the three PRDRIFT_JIRA_* settings (or an http address)
    # is a mistake: it stops the server here, not every delivery with a 500.
    config.read_optional_jira_settings()
    # The embedder too: an unknown PRDRIFT_EMBEDDER, or cloudflare without its two keys, stops the
    # server here (ADR-0023 point 1). Nothing is built: the local model loads on its first text.
    check_embedder_settings()
    # And the code search: an unknown PRDRIFT_CODE_SEARCH_MODE, or the paid mode without
    # PRDRIFT_VOYAGE_API_KEY, stops the server here, not the first PR it checks.
    check_code_search_settings()
    # Deliveries older than 30 days no longer matter: GitHub repeats one within days. Once per
    # start is enough while the server is restarted often (M2); the file storage keeps a fixed
    # number of ids instead and deletes nothing here. With Postgres this is the first query, so a
    # database that is down stops the server now, not at the first delivery.
    make_delivery_log(settings.storage, settings.data_dir).delete_old_deliveries()
    yield


app = FastAPI(title="PRDrift", version=PRDRIFT_VERSION, lifespan=lifespan)
app.include_router(health.router)
app.include_router(checks.router)
app.include_router(webhooks.router)
