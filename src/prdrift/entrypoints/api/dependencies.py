"""What the API endpoints get from outside: settings, the LLM client factory, the GitHub client.

Endpoints ask for these with Depends(...) and never read `config` themselves, so a test replaces
any of them through app.dependency_overrides, without patching module names.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from fastapi import Depends

from prdrift import config
from prdrift.adapters.llm.factory import make_llm_client
from prdrift.adapters.vcs.github import GitHubClient
from prdrift.application.llm_client import LLMClient

# The shape of make_llm_client(): a provider name and an optional model give a ready client.
LLMClientFactory = Callable[[str, str | None], LLMClient]
# Builds a GitHub client from a token.
GitHubClientFactory = Callable[[str], GitHubClient]


@dataclass(frozen=True)
class ApiSettings:
    """The values from `config` that the API reads; frozen, so no request can change them."""

    llm_provider: str
    data_dir: Path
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
        github_webhook_secret=config.GITHUB_WEBHOOK_SECRET,
        github_token=config.GITHUB_TOKEN,
    )


def get_data_dir(settings: Annotated[ApiSettings, Depends(get_settings)]) -> Path:
    """Return the folder for generated data (the LLM ledger)."""
    return settings.data_dir


def get_llm_client_factory() -> LLMClientFactory:
    """Return the function that builds an LLM client for a provider name."""
    return make_llm_client


def get_github_client_factory() -> GitHubClientFactory:
    """Return the function that builds a GitHub client from a token."""
    # A factory and not a ready client from a "yield" dependency: the background check opens and
    # closes its own client. When the code after "yield" runs has changed between FastAPI versions
    # (0.106-0.117 ran it before the response, so a background task found the client closed).
    return GitHubClient
