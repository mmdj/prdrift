"""What the API endpoints get from outside: settings, the storage, the LLM and GitHub clients.

Endpoints ask for these with Depends(...) and never read `config` themselves, so a test replaces
any of them through app.dependency_overrides, without patching module names.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache, partial
from pathlib import Path
from typing import Annotated

from fastapi import Depends

from prdrift import config
from prdrift.adapters.documents.snapshot_readers import SNAPSHOT_READERS
from prdrift.adapters.llm.factory import make_llm_client
from prdrift.adapters.retrieval.factory import make_search_embedders
from prdrift.adapters.retrieval.tree_sitter_chunker import chunk_source_file
from prdrift.adapters.storage.factory import (
    DeliveryLog,
    make_check_cache,
    make_delivery_log,
    make_ledger,
    make_pull_request_comment_store,
    make_pull_request_lock,
    make_run_history,
    make_search_query_cache,
    make_snapshot_store,
)
from prdrift.adapters.storage.local_files import LocalFileStore
from prdrift.adapters.trackers.jira import read_jira_task
from prdrift.adapters.vcs.github import GitHubClient
from prdrift.application.accounting import Ledger
from prdrift.application.ingest_webhook import WebhookStorage
from prdrift.application.llm_client import LLMClient
from prdrift.application.pull_request_lock import PullRequestLock
from prdrift.application.retrieved_code import CodeSearchTools
from prdrift.application.snapshot_store import SnapshotStore
from prdrift.application.task_documents import TaskReader
from prdrift.domain.code_chunks import CodeChunk

# The shape of make_llm_client(): a provider name and an optional model give a ready client.
LLMClientFactory = Callable[[str, str | None], LLMClient]
# Builds a GitHub client from a token.
GitHubClientFactory = Callable[[str], GitHubClient]


@dataclass(frozen=True)
class ApiSettings:
    """The values from `config` that the API reads; frozen, so no request can change them."""

    llm_provider: str
    data_dir: Path
    # "files" or "postgres" (PRDRIFT_STORAGE).
    storage: str
    # repr=False: the secret and the token must not appear when settings are printed or logged.
    github_webhook_secret: str | None = field(repr=False)
    github_token: str | None = field(repr=False)


# One object for the whole server run: the environment does not change while the server works.
# Tests that change `config` call get_settings.cache_clear() (tests/conftest.py does it).
@lru_cache
def get_settings() -> ApiSettings:
    """Return the API settings, read from `config` on the first call and reused after it."""
    return ApiSettings(
        llm_provider=config.LLM_PROVIDER,
        data_dir=config.DATA_DIR,
        storage=config.STORAGE,
        github_webhook_secret=config.GITHUB_WEBHOOK_SECRET,
        github_token=config.GITHUB_TOKEN,
    )


def get_data_dir(settings: Annotated[ApiSettings, Depends(get_settings)]) -> Path:
    """Return the folder for generated data (the files of PRDRIFT_STORAGE=files)."""
    return settings.data_dir


def get_ledger(
    settings: Annotated[ApiSettings, Depends(get_settings)],
    data_dir: Annotated[Path, Depends(get_data_dir)],
) -> Ledger:
    """Return the LLM ledger PRDRIFT_STORAGE names: a file under data_dir, or the table."""
    # The Postgres ledger shares the one engine of the process (storage/factory.py), so a new
    # ledger object per request opens no new connections.
    return make_ledger(settings.storage, data_dir)


def get_delivery_log(settings: Annotated[ApiSettings, Depends(get_settings)]) -> DeliveryLog:
    """Return where the webhook route records the delivery ids it has seen."""
    return make_delivery_log(settings.storage, settings.data_dir)


def get_llm_client_factory() -> LLMClientFactory:
    """Return the function that builds an LLM client for a provider name."""
    return make_llm_client


def get_tracker_task_reader() -> TaskReader | None:
    """Return the function that reads a Jira card, or None when no Jira login is set up."""
    # Read here and not in get_settings(): only a PR whose branch links a card needs Jira. A
    # partial login cannot reach this point: the server's start (app.py lifespan) refuses it.
    jira_settings = config.read_optional_jira_settings()
    if jira_settings is None:
        return None
    return partial(read_jira_task, jira_settings)


def get_github_client_factory() -> GitHubClientFactory:
    """Return the function that builds a GitHub client from a token."""
    # A factory and not a ready client from a "yield" dependency: the background check opens and
    # closes its own client. When the code after "yield" runs has changed between FastAPI versions
    # (0.106-0.117 ran it before the response, so a background task found the client closed).
    return GitHubClient


# One store per storage kind and folder for the whole server run: the Postgres store holds the
# engine with its connection pool, and a new engine per delivery would open new connections every
# time. Keyed by the arguments, so a test with another data folder gets a store of its own.
@lru_cache
def get_snapshot_store(storage: str, data_dir: Path) -> SnapshotStore:
    """Return the snapshot store for these settings, built on the first call and reused after it."""
    return make_snapshot_store(storage, data_dir)


# One lock object per storage kind for the whole server run: every delivery of a PR must meet the
# same lock, and get_webhook_storage() below runs once per delivery.
@lru_cache
def get_pull_request_lock(storage: str) -> PullRequestLock:
    """Return the per-PR lock for this storage kind, built on the first call and reused after it."""
    return make_pull_request_lock(storage)


def chunk_file_for_search(
    path: str, text: str, max_search_text_bytes: int | None
) -> list[CodeChunk]:
    """Cut one file into chunks that fit the code search embedder's byte limit with their header."""
    return chunk_source_file(path, text, max_search_text_bytes=max_search_text_bytes)


def get_code_search_tools(storage: str, data_dir: Path) -> CodeSearchTools:
    """Return what a run needs to check a PR over the size cap; no embedder is made here."""
    return CodeSearchTools(
        search_query_cache=make_search_query_cache(storage, data_dir),
        # Made per run that needs it: a server without the search keys still checks smaller PRs,
        # and the app's start has already refused an unknown mode or a paid mode without its key.
        make_search_embedders=make_search_embedders,
        chunk_file=chunk_file_for_search,
        chunks_per_requirement=config.read_chunks_per_requirement(),
    )


def get_webhook_storage(settings: Annotated[ApiSettings, Depends(get_settings)]) -> WebhookStorage:
    """Return where webhook runs keep their data, and the lock that runs one check per PR."""
    # The PRD copies stay files in both storages (draft decision D-10); the rest follows
    # PRDRIFT_STORAGE. No database Session is made here: each store opens its own short one from
    # the shared engine, so the background check never uses a Session closed after the response.
    local_store = LocalFileStore(settings.data_dir)
    return WebhookStorage(
        snapshot_store=get_snapshot_store(settings.storage, settings.data_dir),
        snapshot_readers=SNAPSHOT_READERS,
        save_source_document=local_store.save_source_document,
        check_cache=make_check_cache(settings.storage, settings.data_dir),
        ledger=make_ledger(settings.storage, settings.data_dir),
        pull_request_comments=make_pull_request_comment_store(settings.storage, settings.data_dir),
        pull_request_lock=get_pull_request_lock(settings.storage),
        run_history=make_run_history(settings.storage),
        code_search=get_code_search_tools(settings.storage, settings.data_dir),
    )
