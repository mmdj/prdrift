"""Fixtures shared by all tests."""

import pytest

from prdrift import config
from prdrift.application import accounting
from prdrift.entrypoints.api.app import app as api_app
from prdrift.entrypoints.api.dependencies import get_settings


@pytest.fixture(autouse=True)
def keep_generated_data_out_of_the_repo(tmp_path, monkeypatch):
    """Point the default ledger and the data folder into tmp_path (autouse: no test can forget).

    A fake LLM call written into the real data/ledger.jsonl would spoil the cost baseline unseen.
    The CLI builds its paths from config.DATA_DIR when it runs, so that is replaced too.
    """
    monkeypatch.setattr(accounting, "LEDGER_PATH", tmp_path / "default_ledger.jsonl")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")


@pytest.fixture(autouse=True)
def reset_api_dependencies():
    """Give every test fresh API settings and no dependency overrides (autouse: none can leak).

    get_settings() keeps its first result (lru_cache). Without the reset, a test would get the
    DATA_DIR and secrets that an earlier test saw. The overrides dict belongs to the one app
    object that all tests share, so an override left behind would change the next test.
    """
    get_settings.cache_clear()
    yield
    api_app.dependency_overrides.clear()
    get_settings.cache_clear()
