"""Fixtures shared by all tests."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from prdrift import config
from prdrift.adapters.llm.factory import API_KEY_VARIABLES
from prdrift.entrypoints.api.app import app as api_app
from prdrift.entrypoints.api.dependencies import get_settings


@pytest.fixture(autouse=True)
def keep_generated_data_out_of_the_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the data folder into tmp_path (autouse: no test can forget).

    A fake LLM call written into the real data/ledger.jsonl would spoil the cost baseline unseen.
    The CLI builds its paths, the ledger's too, from config.DATA_DIR when it runs.
    """
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")


@pytest.fixture(autouse=True)
def hide_the_developers_provider_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every LLM provider key and use the keyless default provider (autouse).

    Without this a test passes or fails depending on the machine and on --env-file: the owner's
    Windows user variables hold CLOUDFLARE_API_TOKEN (cloudflare then counts as ready), and .env
    sets PRDRIFT_LLM_PROVIDER=groq with a real key. A test that needs a key or another provider
    sets it itself.
    """
    for variables in API_KEY_VARIABLES.values():
        for variable in variables:
            monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(config, "LLM_PROVIDER", "ollama")
    # The embedder too: a PRDRIFT_EMBEDDER=cloudflare in .env would need the keys removed above.
    monkeypatch.delenv(config.EMBEDDER_VARIABLE, raising=False)
    monkeypatch.delenv(config.CODE_SEARCH_MODE_VARIABLE, raising=False)


@pytest.fixture(autouse=True)
def hide_the_developers_jira_login(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove the PRDRIFT_JIRA_* settings (autouse): no test may reach the real Jira.

    With "uv run --env-file .env" they hold the owner's real login. A test of Jira sets fake
    values itself and fakes the HTTP answers.
    """
    for name in ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN"):
        monkeypatch.setattr(config, name, None)


@pytest.fixture(autouse=True)
def use_file_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    """Use the file storage, whatever .env says (autouse).

    With PRDRIFT_STORAGE=postgres in .env, every CLI and API test would reach the developer's
    database. A test of the Postgres path sets the storage itself; the database tests in
    tests/integration/ pass their own connection.
    """
    monkeypatch.setattr(config, "STORAGE", "files")


@pytest.fixture(autouse=True)
def reset_api_dependencies() -> Iterator[None]:
    """Give every test fresh API settings and no dependency overrides (autouse: none can leak).

    get_settings() keeps its first result (lru_cache). Without the reset, a test would get the
    DATA_DIR and secrets that an earlier test saw. The overrides dict belongs to the one app
    object that all tests share, so an override left behind would change the next test.
    """
    get_settings.cache_clear()
    yield
    api_app.dependency_overrides.clear()
    get_settings.cache_clear()
