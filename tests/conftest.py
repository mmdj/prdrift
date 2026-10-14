"""Fixtures shared by all tests."""

import pytest

from prdrift.application import accounting


@pytest.fixture(autouse=True)
def keep_ledger_out_of_the_repo(tmp_path, monkeypatch):
    """Point the default ledger to a temporary file in every test (autouse: no test can forget).

    A fake LLM call written into the real data/ledger.jsonl would spoil the cost baseline unseen.
    """
    monkeypatch.setattr(accounting, "LEDGER_PATH", tmp_path / "default_ledger.jsonl")
