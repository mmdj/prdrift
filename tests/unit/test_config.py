import importlib

import pytest

from prdrift import config


def test_wrong_provider_in_the_environment_does_not_break_import(monkeypatch):
    # A typo left in the shell must not stop programs that never use the value.
    monkeypatch.setenv("PRDRIFT_LLM_PROVIDER", "grok")
    try:
        reloaded_config = importlib.reload(config)
        assert reloaded_config.LLM_PROVIDER == "grok"
    finally:
        # undo() brings back the shell's own value (or its absence), then config reads it again.
        monkeypatch.undo()
        importlib.reload(config)


def test_timeout_defaults_to_300_seconds(monkeypatch):
    monkeypatch.setattr(config, "LLM_TIMEOUT_SECONDS_TEXT", str(config.DEFAULT_LLM_TIMEOUT_SECONDS))

    assert config.read_llm_timeout_seconds() == 300.0


def test_timeout_reads_a_number_of_seconds(monkeypatch):
    monkeypatch.setattr(config, "LLM_TIMEOUT_SECONDS_TEXT", "45.5")

    assert config.read_llm_timeout_seconds() == 45.5


@pytest.mark.parametrize("bad_value", ["two minutes", "0", "-5", "nan", ""])
def test_bad_timeout_raises_naming_the_variable(monkeypatch, bad_value):
    monkeypatch.setattr(config, "LLM_TIMEOUT_SECONDS_TEXT", bad_value)

    with pytest.raises(ValueError, match="PRDRIFT_LLM_TIMEOUT_SECONDS"):
        config.read_llm_timeout_seconds()


def test_bad_timeout_in_the_environment_does_not_break_import(monkeypatch):
    monkeypatch.setenv("PRDRIFT_LLM_TIMEOUT_SECONDS", "soon")
    try:
        reloaded_config = importlib.reload(config)
        assert reloaded_config.LLM_TIMEOUT_SECONDS_TEXT == "soon"
    finally:
        monkeypatch.undo()
        importlib.reload(config)
