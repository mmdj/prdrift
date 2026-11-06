import importlib
from pathlib import Path

import pytest

from prdrift import config

EXAMPLE_CONFIG_PATH = Path(__file__).parents[2] / "cases" / "prdrift.yml"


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


def test_empty_webhook_secret_counts_as_not_set(monkeypatch):
    # .env.example has "PRDRIFT_GITHUB_WEBHOOK_SECRET=": an empty key would let anyone sign.
    monkeypatch.setenv("PRDRIFT_GITHUB_WEBHOOK_SECRET", "")
    try:
        reloaded_config = importlib.reload(config)
        assert reloaded_config.GITHUB_WEBHOOK_SECRET is None
    finally:
        monkeypatch.undo()
        importlib.reload(config)


def test_github_token_is_read_and_an_empty_one_counts_as_not_set(monkeypatch):
    # .env.example has "PRDRIFT_GITHUB_TOKEN=": an empty value must not reach an Authorization header.
    try:
        monkeypatch.setenv("PRDRIFT_GITHUB_TOKEN", "")
        assert importlib.reload(config).GITHUB_TOKEN is None
        monkeypatch.setenv("PRDRIFT_GITHUB_TOKEN", "github_pat_example")
        assert importlib.reload(config).GITHUB_TOKEN == "github_pat_example"
    finally:
        monkeypatch.undo()
        importlib.reload(config)


# --- .prdrift.yml ---
# config is used as "config.X" in every test below: the tests above reload the module, which
# makes new classes, and an old class kept from "from ... import" would no longer match.


def write_config(tmp_path, text):
    config_path = tmp_path / ".prdrift.yml"
    config_path.write_text(text, encoding="utf-8")
    return config_path


def load_error_message(tmp_path, text):
    """Load a config that must fail and return its error message."""
    with pytest.raises(config.RepositoryConfigError) as error_info:
        config.load_repository_config(write_config(tmp_path, text))
    return str(error_info.value)


def test_missing_file_gives_the_defaults(tmp_path):
    repository_config = config.load_repository_config(tmp_path / ".prdrift.yml")

    assert repository_config == config.RepositoryConfig()
    assert repository_config.critical_categories == ["limit", "security"]
    assert repository_config.budget_usd_per_pr == 0.05
    assert repository_config.triggers.on_pull_request is True


@pytest.mark.parametrize("text", ["", "# only a comment\n", "---\n"])
def test_empty_file_gives_the_defaults(tmp_path, text):
    repository_config = config.load_repository_config(write_config(tmp_path, text))

    assert repository_config == config.RepositoryConfig()


def test_the_example_file_loads():
    repository_config = config.load_repository_config(EXAMPLE_CONFIG_PATH)

    assert repository_config.documents[0].prd == "cases/criteria.md"
    assert repository_config.documents[0].paths == ["pricing.py"]
    assert repository_config.ignored_paths == ["docs/**"]


def test_default_lists_are_not_shared_between_configs():
    first_config = config.RepositoryConfig()
    first_config.critical_categories.append("ui")

    assert config.RepositoryConfig().critical_categories == ["limit", "security"]


def test_typo_in_a_field_name_fails_and_names_the_field(tmp_path):
    message = load_error_message(tmp_path, "ignore_paths:\n  - docs/**\n")

    assert ".prdrift.yml" in message
    assert "ignore_paths: Extra inputs are not permitted" in message


def test_every_problem_gets_its_own_line(tmp_path):
    message = load_error_message(tmp_path, "budget_usd_per_pr: 0\ncritical_categories: [speed]\n")

    # Problems come in the order of the fields in RepositoryConfig, not of the lines in the file.
    problem_lines = message.splitlines()[1:]
    assert len(problem_lines) == 2
    assert problem_lines[0].startswith("  critical_categories.0: ")
    assert problem_lines[1].startswith("  budget_usd_per_pr: ")


# "yes" is True in YAML 1.1, and ".nan" is YAML's "not a number".
@pytest.mark.parametrize("budget", ["0", "-1", "5.01", "yes", ".nan"])
def test_budget_outside_the_range_fails(tmp_path, budget):
    message = load_error_message(tmp_path, f"budget_usd_per_pr: {budget}\n")

    assert "budget_usd_per_pr" in message


def test_unknown_critical_category_fails(tmp_path):
    message = load_error_message(tmp_path, "critical_categories: [speed]\n")

    assert "critical_categories.0" in message


@pytest.mark.parametrize(
    "bad_path",
    ["../secrets", "docs/../../secrets", "..\\secrets", "/etc/passwd", "C:/secrets", "", "   "],
)
def test_path_outside_the_repository_fails(tmp_path, bad_path):
    text = (
        "documents:\n"
        "  - prd: docs/prd.md\n"
        f"    paths: ['{bad_path}']\n"
        f"ignored_paths: ['{bad_path}']\n"
    )

    message = load_error_message(tmp_path, text)

    assert "documents.0.paths.0" in message
    assert "ignored_paths.0" in message


def test_prd_path_outside_the_repository_fails(tmp_path):
    message = load_error_message(tmp_path, "documents:\n  - prd: ../secrets\n    paths: [src/**]\n")

    assert "documents.0.prd: Value error, must not contain '..'" in message


def test_document_without_paths_fails(tmp_path):
    message = load_error_message(tmp_path, "documents:\n  - prd: docs/prd.md\n    paths: []\n")

    assert "documents.0.paths" in message


def test_yaml_no_is_not_turned_into_a_prd_path(tmp_path):
    # YAML 1.1 reads a bare "no" as False; a PRD path must be a string, so it fails.
    message = load_error_message(tmp_path, "documents:\n  - prd: no\n    paths: [src/**]\n")

    assert "documents.0.prd: Input should be a valid string" in message


def test_quoted_no_is_a_valid_prd_path(tmp_path):
    config_path = write_config(tmp_path, "documents:\n  - prd: 'no'\n    paths: [src/**]\n")

    assert config.load_repository_config(config_path).documents[0].prd == "no"


def test_yaml_syntax_error_names_the_file_and_the_line(tmp_path):
    message = load_error_message(tmp_path, "version: 1\nignored_paths: [docs/**\n")

    # The list is never closed, so PyYAML notices it at the end of the file: line 3.
    assert message.startswith(".prdrift.yml: line 3: YAML syntax error: ")


def test_top_level_list_fails_with_the_line(tmp_path):
    message = load_error_message(tmp_path, "# settings\n- version: 1\n")

    assert message.startswith(".prdrift.yml: line 2: the top level must be settings")


def test_aliases_are_refused(tmp_path):
    text = "ignored_paths: &paths [docs/**]\ndocuments:\n  - prd: a.md\n    paths: *paths\n"

    message = load_error_message(tmp_path, text)

    assert "line 4: aliases (*name) are not allowed" in message


def test_an_anchor_without_an_alias_is_harmless(tmp_path):
    config_path = write_config(tmp_path, "ignored_paths: &paths [docs/**]\n")

    assert config.load_repository_config(config_path).ignored_paths == ["docs/**"]


def test_duplicate_top_level_key_fails_with_its_line(tmp_path):
    text = (
        "documents:\n"
        "  - prd: a.md\n"
        "    paths: [a.py]\n"
        "documents:\n"
        "  - prd: b.md\n"
        "    paths: [b.py]\n"
    )

    message = load_error_message(tmp_path, text)

    assert message == ".prdrift.yml: line 4: duplicate key 'documents'"


def test_duplicate_key_inside_a_document_fails(tmp_path):
    text = "documents:\n  - prd: a.md\n    paths: [a.py]\n    prd: b.md\n"

    message = load_error_message(tmp_path, text)

    assert message == ".prdrift.yml: line 4: duplicate key 'prd'"


def make_nested_lists(depth):
    """Return a config line with 'depth' lists inside each other, like [[[]]] for 3."""
    return "ignored_paths: " + "[" * depth + "]" * depth + "\n"


def test_nesting_at_the_limit_reaches_the_field_checks(tmp_path):
    # The top mapping is level 1, so one list less than the limit makes exactly the limit.
    message = load_error_message(tmp_path, make_nested_lists(config.MAX_YAML_NESTING - 1))

    assert "is not a valid PRDrift config" in message


@pytest.mark.parametrize("depth", [10, 5000])
def test_nesting_above_the_limit_is_refused_without_recursion_error(tmp_path, depth):
    # Without the limit PyYAML itself crashes with RecursionError at a few hundred levels.
    message = load_error_message(tmp_path, make_nested_lists(depth))

    assert message == f".prdrift.yml: line 1: nested deeper than {config.MAX_YAML_NESTING} levels"


def test_too_big_file_is_refused_before_parsing(tmp_path):
    text = "# " + "x" * config.MAX_REPOSITORY_CONFIG_BYTES + "\n"

    message = load_error_message(tmp_path, text)

    assert "more than" in message


def test_byte_order_mark_and_windows_line_endings_are_read(tmp_path):
    config_path = tmp_path / ".prdrift.yml"
    text = "﻿budget_usd_per_pr: 0.1\r\nignored_paths: [docs/**]\r\n"
    config_path.write_bytes(text.encode("utf-8"))

    repository_config = config.load_repository_config(config_path)

    assert repository_config.budget_usd_per_pr == 0.1
    assert repository_config.ignored_paths == ["docs/**"]


def test_typo_inside_triggers_fails(tmp_path):
    # Ignored, the typo would leave automatic checks on although the user turned them off.
    message = load_error_message(tmp_path, "triggers:\n  on_pull_requests: false\n")

    assert "triggers.on_pull_requests: Extra inputs are not permitted" in message


def test_typo_inside_a_document_fails(tmp_path):
    text = "documents:\n  - prd: a.md\n    paths: [a.py]\n    path: [b.py]\n"

    message = load_error_message(tmp_path, text)

    assert "documents.0.path: Extra inputs are not permitted" in message


def test_unknown_format_version_fails(tmp_path):
    message = load_error_message(tmp_path, "version: 2\n")

    assert "version: Input should be 1" in message


def test_budget_at_the_upper_limit_is_accepted(tmp_path):
    config_path = write_config(tmp_path, "budget_usd_per_pr: 5\n")

    assert config.load_repository_config(config_path).budget_usd_per_pr == 5.0


def test_colon_in_a_file_name_is_refused_as_a_windows_drive(tmp_path):
    # A known limit, kept on purpose: "a:b.md" is a drive-relative path on Windows.
    message = load_error_message(tmp_path, "ignored_paths: ['a:b.md']\n")

    assert "ignored_paths.0: Value error, must be relative to the repository root" in message


def test_a_folder_instead_of_the_file_fails(tmp_path):
    (tmp_path / ".prdrift.yml").mkdir()

    with pytest.raises(config.RepositoryConfigError, match=r"^\.prdrift\.yml: not a file$"):
        config.load_repository_config(tmp_path / ".prdrift.yml")
