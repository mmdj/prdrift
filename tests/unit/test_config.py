import importlib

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
