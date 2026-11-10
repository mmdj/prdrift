from prdrift import config
from prdrift.adapters.vcs.github import GitHubClient
from prdrift.entrypoints.api.dependencies import get_github_client_factory, get_settings


def test_settings_are_read_from_config_once_and_reused(monkeypatch):
    monkeypatch.setattr(config, "LLM_PROVIDER", "groq")

    first_settings = get_settings()
    # A later change is not seen until the cache is cleared: settings are read once per server.
    monkeypatch.setattr(config, "LLM_PROVIDER", "anthropic")

    assert first_settings.llm_provider == "groq"
    assert first_settings.data_dir == config.DATA_DIR
    assert get_settings() is first_settings


def test_settings_do_not_show_the_secret_or_the_token(monkeypatch):
    monkeypatch.setattr(config, "GITHUB_WEBHOOK_SECRET", "secret-123")
    monkeypatch.setattr(config, "GITHUB_TOKEN", "token-456")

    settings_text = repr(get_settings())

    assert "secret-123" not in settings_text
    assert "token-456" not in settings_text


def test_github_client_factory_builds_a_client_that_a_with_block_closes():
    make_github_client = get_github_client_factory()

    with make_github_client("test-token") as github_client:
        assert isinstance(github_client, GitHubClient)
        assert not github_client.http_client.is_closed

    assert github_client.http_client.is_closed
