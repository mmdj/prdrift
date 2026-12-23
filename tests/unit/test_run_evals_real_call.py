"""The whole eval run with a real model; runs only by hand: uv run --env-file .env pytest -m eval -s.

It costs one or more LLM calls per case, so it never runs in CI or by default. It checks that every
case could be run, not how good the answers are: the report says that, and a person reads it.
"""

import os
import subprocess
import sys

import pytest

from prdrift import config

pytestmark = pytest.mark.eval

# Read when the module is imported: the autouse fixtures of conftest.py remove every provider key
# before each test, so that no other test can reach a real model by accident.
REAL_ENVIRONMENT = dict(os.environ)


def test_every_eval_case_can_be_run_with_the_real_model():
    # A process of its own gets the real settings and writes to the real ledger, as by hand.
    completed = subprocess.run(
        [sys.executable, "-m", "evals.run_evals"],
        cwd=config.REPO_ROOT,
        env=REAL_ENVIRONMENT,
        check=False,
    )

    assert completed.returncode == 0, "a case could not be run: see the output above"
