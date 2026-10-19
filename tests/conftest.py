"""Fixtures shared by all tests."""

import pytest

from prdrift import config
from prdrift.application import accounting


@pytest.fixture(autouse=True)
def keep_generated_data_out_of_the_repo(tmp_path, monkeypatch):
    """Point the default ledger and the data folder into tmp_path (autouse: no test can forget).

    A fake LLM call written into the real data/ledger.jsonl would spoil the cost baseline unseen.
    The CLI builds its paths from config.DATA_DIR when it runs, so that is replaced too.
    """
    monkeypatch.setattr(accounting, "LEDGER_PATH", tmp_path / "default_ledger.jsonl")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
