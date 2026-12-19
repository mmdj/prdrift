import runpy
from pathlib import Path
from typing import Any

import pytest
import yaml

from prdrift import config

EXAMPLE_CONFIG_PATH = Path(__file__).parents[2] / "cases" / "prdrift.yml"


def run_config_module() -> dict[str, Any]:
    """Run config.py again with the current environment and return its names and values.

    importlib.reload() would replace the classes in the real module, and an `except` in code that
    imported the old class would stop matching in every later test.
    """
    return runpy.run_path(config.__file__)


def test_wrong_provider_in_the_environment_does_not_break_import(monkeypatch):
    # A typo left in the shell must not stop programs that never use the value.
    monkeypatch.setenv("PRDRIFT_LLM_PROVIDER", "grok")

    assert run_config_module()["LLM_PROVIDER"] == "grok"


def test_storage_defaults_to_files(monkeypatch):
    monkeypatch.delenv("PRDRIFT_STORAGE", raising=False)

    assert run_config_module()["STORAGE"] == "files"


def test_storage_reads_postgres(monkeypatch):
    monkeypatch.setenv("PRDRIFT_STORAGE", "postgres")

    assert run_config_module()["STORAGE"] == "postgres"


def test_unknown_storage_stops_the_program_at_import(monkeypatch):
    # Unlike the provider: a typo here would silently keep the state in files.
    monkeypatch.setenv("PRDRIFT_STORAGE", "postgress")

    with pytest.raises(ValueError, match="PRDRIFT_STORAGE must be 'files' or 'postgres'"):
        run_config_module()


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

    assert run_config_module()["LLM_TIMEOUT_SECONDS_TEXT"] == "soon"


def test_missing_database_url_does_not_break_import(monkeypatch):
    # Programs that keep their state in data/ must run without a database.
    monkeypatch.delenv("PRDRIFT_DATABASE_URL", raising=False)

    assert run_config_module()["DATABASE_URL"] is None


def test_empty_database_url_counts_as_not_set(monkeypatch):
    monkeypatch.setenv("PRDRIFT_DATABASE_URL", "")

    assert run_config_module()["DATABASE_URL"] is None


def test_missing_database_url_raises_naming_the_variable(monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", None)

    with pytest.raises(ValueError, match="PRDRIFT_DATABASE_URL is not set"):
        config.read_database_url()


def test_database_url_with_the_example_placeholder_raises(monkeypatch):
    # Copied from .env.example without putting the password in.
    monkeypatch.setattr(
        config, "DATABASE_URL", "postgresql+psycopg://prdrift:{password}@127.0.0.1:5432/prdrift"
    )

    with pytest.raises(ValueError, match="still contains") as error_info:
        config.read_database_url()
    # The message must not repeat the URL: a real one carries the password.
    assert "127.0.0.1" not in str(error_info.value)


def test_database_url_is_returned_unchanged(monkeypatch):
    database_url = "postgresql+psycopg://prdrift:secret@127.0.0.1:5432/prdrift"
    monkeypatch.setattr(config, "DATABASE_URL", database_url)

    assert config.read_database_url() == database_url


def test_empty_webhook_secret_counts_as_not_set(monkeypatch):
    # .env.example has "PRDRIFT_GITHUB_WEBHOOK_SECRET=": an empty key would let anyone sign.
    monkeypatch.setenv("PRDRIFT_GITHUB_WEBHOOK_SECRET", "")

    assert run_config_module()["GITHUB_WEBHOOK_SECRET"] is None


def test_github_token_is_read_and_an_empty_one_counts_as_not_set(monkeypatch):
    # .env.example has "PRDRIFT_GITHUB_TOKEN=": an empty value must not reach an Authorization header.
    monkeypatch.setenv("PRDRIFT_GITHUB_TOKEN", "")
    assert run_config_module()["GITHUB_TOKEN"] is None

    monkeypatch.setenv("PRDRIFT_GITHUB_TOKEN", "github_pat_example")
    assert run_config_module()["GITHUB_TOKEN"] == "github_pat_example"


# --- .prdrift.yml ---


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


def test_the_own_repository_file_checks_only_on_a_comment():
    own_config_path = Path(__file__).parents[2] / config.REPOSITORY_CONFIG_FILE_NAME

    repository_config = config.load_repository_config(own_config_path)

    assert repository_config.documents[0].document == "current-task"
    assert repository_config.documents[0].paths == ["src/**", "tests/**"]
    assert repository_config.triggers.on_pull_request is False
    assert repository_config.triggers.comment_command is True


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


def test_registered_document_name_is_accepted(tmp_path):
    repository_config = config.load_repository_config(
        write_config(tmp_path, "documents:\n  - document: pricing\n    paths: [src/**]\n")
    )

    [document] = repository_config.documents
    assert document.document == "pricing"
    assert document.prd is None


def test_document_with_both_a_name_and_a_file_fails(tmp_path):
    message = load_error_message(
        tmp_path, "documents:\n  - document: pricing\n    prd: docs/prd.md\n    paths: [src/**]\n"
    )

    assert "documents.0: Value error, set only one of 'document'" in message


def test_document_with_neither_a_name_nor_a_file_fails(tmp_path):
    message = load_error_message(tmp_path, "documents:\n  - paths: [src/**]\n")

    assert "documents.0: Value error, needs 'document' (a registered name) or 'prd'" in message


@pytest.mark.parametrize(
    ("bad_name", "expected_problem"),
    [
        ("''", "must not be empty"),
        ("' pricing'", "must not start or end with a space"),
        ("x" * 201, "must be at most 200 characters long"),
        # The names of Jira cards: a file under one would become a version of the card.
        ("'jira:DRIFT-41'", "must not start with 'jira:', which names Jira cards"),
        ("'Jira:DRIFT-41'", "must not start with 'jira:', which names Jira cards"),
    ],
)
def test_bad_document_name_fails(tmp_path, bad_name, expected_problem):
    message = load_error_message(
        tmp_path, f"documents:\n  - document: {bad_name}\n    paths: [src/**]\n"
    )

    assert f"documents.0.document: Value error, {expected_problem}" in message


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


def test_yaml_error_without_a_position_is_still_a_config_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # PyYAML's MarkedYAMLError may come without problem_mark; the message then has no line.
    def fail_without_position(text: str) -> None:
        raise yaml.MarkedYAMLError(problem="cannot read this value")

    monkeypatch.setattr(config.yaml, "safe_load", fail_without_position)

    with pytest.raises(config.RepositoryConfigError) as error_info:
        config.parse_repository_config("version: 1\n", ".prdrift.yml")

    assert str(error_info.value) == ".prdrift.yml: YAML syntax error: cannot read this value"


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


def test_parse_gives_the_same_config_as_the_file_wrapper(tmp_path):
    text = "documents:\n  - prd: docs/prd.md\n    paths: [src/**]\nignored_paths: [docs/**]\n"

    parsed = config.parse_repository_config(text, ".prdrift.yml")

    assert parsed == config.load_repository_config(write_config(tmp_path, text))
    assert parsed.documents[0].prd == "docs/prd.md"


@pytest.mark.parametrize("text", ["", "# only a comment\n", "---\n"])
def test_parse_of_empty_text_gives_the_defaults(text):
    assert config.parse_repository_config(text, ".prdrift.yml") == config.RepositoryConfig()


@pytest.mark.parametrize(
    ("text", "expected_problem"),
    [
        ("a: [1\n", "YAML syntax error"),
        ("- one\n", "the top level must be settings"),
        ("base: &anchor {}\nother: *anchor\n", "aliases (*name) are not allowed"),
        ("version: 1\nversion: 1\n", "duplicate key 'version'"),
        ("[" * 11 + "]" * 11, "nested deeper than 10 levels"),
        ("unknown_field: 1\n", "unknown_field"),
        ("ignored_paths: [../secrets]\n", "must not contain '..'"),
    ],
)
def test_parse_keeps_every_check_and_names_the_given_file(text, expected_problem):
    with pytest.raises(config.RepositoryConfigError) as error_info:
        config.parse_repository_config(text, "base-branch.yml")

    assert "base-branch.yml" in str(error_info.value)
    assert expected_problem in str(error_info.value)


def test_parse_counts_bytes_not_characters():
    # Two bytes per letter: under the limit in characters, over it in bytes.
    text = "# " + "\u05d0" * (config.MAX_REPOSITORY_CONFIG_BYTES // 2 + 1)

    with pytest.raises(config.RepositoryConfigError, match="more than 64000"):
        config.parse_repository_config(text, ".prdrift.yml")


def test_the_file_wrapper_still_reports_the_file_name(tmp_path):
    config_path = tmp_path / "custom.yml"
    config_path.write_text("- one\n", encoding="utf-8")

    with pytest.raises(config.RepositoryConfigError, match=r"^custom\.yml: line 1"):
        config.load_repository_config(config_path)


def test_parse_refuses_too_big_text():
    text = "# " + "x" * config.MAX_REPOSITORY_CONFIG_BYTES

    with pytest.raises(config.RepositoryConfigError, match="big.yml: .* more than 64000"):
        config.parse_repository_config(text, "big.yml")


def test_parse_accepts_text_exactly_at_the_size_limit():
    text = "#" * config.MAX_REPOSITORY_CONFIG_BYTES

    assert config.parse_repository_config(text, ".prdrift.yml") == config.RepositoryConfig()


@pytest.mark.parametrize(
    ("bad_path", "expected_problem"),
    [
        (r"src\pricing\*.py", "must use '/'"),
        (r"docs\prd.md", "must use '/'"),
        ("docs/", "for a folder write 'folder/**'"),
    ],
)
def test_a_path_that_could_never_match_is_refused(tmp_path, bad_path, expected_problem):
    message = load_error_message(tmp_path, f"ignored_paths: ['{bad_path}']\n")

    assert "ignored_paths.0" in message
    assert expected_problem in message


def test_a_prd_path_with_a_backslash_is_refused(tmp_path):
    text = "documents:\n  - prd: 'docs\\prd.md'\n    paths: [src/**]\n"

    assert "must use '/'" in load_error_message(tmp_path, text)


@pytest.mark.parametrize(
    "pattern",
    ["src/**/*.py", "**/*.test.*", "src/**/**/a.py", "a*b*c*", "a*/b*/c*"],
)
def test_ordinary_globs_fit_the_limits(pattern):
    assert config.check_repository_glob(pattern) == pattern


@pytest.mark.parametrize(
    ("pattern", "expected_problem"),
    [
        ("a*a*a*a*b", "at most 3 wildcards"),
        ("a*a*/a*a*/b", "at most 3 wildcards"),
        ("**/a*a*a*", "at most 3 wildcards"),
        ("a**b**", "at most 3 wildcards"),
        ("**/a/**/b/**/c", "at most 2 '**'"),
    ],
)
def test_globs_that_could_hang_the_matcher_are_refused(tmp_path, pattern, expected_problem):
    message = load_error_message(tmp_path, f"ignored_paths: ['{pattern}']\n")

    assert "ignored_paths.0" in message
    assert expected_problem in message


def test_the_glob_limits_apply_to_document_paths_too(tmp_path):
    text = "documents:\n  - prd: docs/prd.md\n    paths: ['a*a*a*a*b']\n"

    assert "documents.0.paths.0" in load_error_message(tmp_path, text)


def test_a_prd_path_is_not_limited_as_a_glob():
    document = config.DocumentMapping(prd="docs/a*a*a*a*.md", paths=["src/**"])

    assert document.prd == "docs/a*a*a*a*.md"


def make_patterns(count):
    return [f"folder{index}/**" for index in range(count)]


def test_the_pattern_count_at_the_limit_is_accepted():
    patterns = make_patterns(config.MAX_REPOSITORY_PATTERNS)

    assert len(config.RepositoryConfig(ignored_paths=patterns).ignored_paths) == 100


def test_document_and_ignored_patterns_are_counted_together(tmp_path):
    ignored = ", ".join(make_patterns(config.MAX_REPOSITORY_PATTERNS))
    text = f"documents:\n  - prd: docs/prd.md\n    paths: [src/**]\nignored_paths: [{ignored}]\n"

    assert "101 path patterns, more than the limit of 100" in load_error_message(tmp_path, text)


def test_default_provider_is_cloudflare(monkeypatch):
    # A free cloud provider: Ollama Cloud needs paid credits, local models are too slow.
    monkeypatch.delenv("PRDRIFT_LLM_PROVIDER", raising=False)

    assert run_config_module()["LLM_PROVIDER"] == "cloudflare"


def set_jira_settings(
    monkeypatch, base_url="https://example.atlassian.net", email="a@b.c", api_token="token-1"
):
    monkeypatch.setattr(config, "JIRA_BASE_URL", base_url)
    monkeypatch.setattr(config, "JIRA_EMAIL", email)
    monkeypatch.setattr(config, "JIRA_API_TOKEN", api_token)


def test_jira_settings_are_read_and_the_token_is_hidden(monkeypatch):
    set_jira_settings(monkeypatch, base_url="https://example.atlassian.net/")

    settings = config.read_jira_settings()

    assert settings.base_url == "https://example.atlassian.net"
    assert settings.api_token.get_secret_value() == "token-1"
    assert "token-1" not in repr(settings)


def test_missing_jira_settings_are_named(monkeypatch):
    set_jira_settings(monkeypatch, email=None, api_token=None)

    with pytest.raises(ValueError) as error_info:
        config.read_jira_settings()

    assert str(error_info.value).startswith(
        "Jira is not set up: PRDRIFT_JIRA_EMAIL, PRDRIFT_JIRA_API_TOKEN missing"
    )


@pytest.mark.parametrize(
    ("missing_setting", "missing_name"),
    [
        ("base_url", "PRDRIFT_JIRA_BASE_URL"),
        ("email", "PRDRIFT_JIRA_EMAIL"),
        ("api_token", "PRDRIFT_JIRA_API_TOKEN"),
    ],
)
def test_each_missing_jira_setting_alone_is_named(
    monkeypatch: pytest.MonkeyPatch, missing_setting: str, missing_name: str
) -> None:
    # One unset value must stop the run with its name, not fail later on a None.
    set_jira_settings(monkeypatch, **{missing_setting: None})

    with pytest.raises(ValueError) as error_info:
        config.read_jira_settings()

    assert str(error_info.value).startswith(f"Jira is not set up: {missing_name} missing;")


def test_empty_jira_token_counts_as_not_set(monkeypatch):
    monkeypatch.setenv("PRDRIFT_JIRA_API_TOKEN", "")

    assert run_config_module()["JIRA_API_TOKEN"] is None


@pytest.mark.parametrize(
    "base_url", ["http://example.atlassian.net", "https://me:token-1@example.atlassian.net"]
)
def test_jira_address_without_https_or_with_a_login_is_refused(monkeypatch, base_url):
    set_jira_settings(monkeypatch, base_url=base_url)

    with pytest.raises(ValueError) as error_info:
        config.read_jira_settings()

    assert "PRDRIFT_JIRA_BASE_URL must look like https://{site}.atlassian.net" in str(
        error_info.value
    )
    assert "token-1" not in str(error_info.value)


def test_jira_project_is_read_from_the_repository_config():
    repository_config = config.parse_repository_config("jira:\n  project: DRIFT\n", ".prdrift.yml")

    assert repository_config.jira is not None
    assert repository_config.jira.project == "DRIFT"


def test_repository_config_without_jira_links_no_card():
    assert config.parse_repository_config("version: 1\n", ".prdrift.yml").jira is None


@pytest.mark.parametrize(
    "jira_text",
    [
        "jira:\n  project: drift\n",
        "jira:\n  project: DRIFT-41\n",
        "jira:\n  project: D\n",
        "jira:\n  project: 123\n",
        "jira:\n  project: ''\n",
        "jira:\n  project: DRIFT\n  token: abc\n",
        "jira: DRIFT\n",
    ],
)
def test_wrong_jira_project_is_refused(jira_text):
    with pytest.raises(config.RepositoryConfigError) as error_info:
        config.parse_repository_config(jira_text, ".prdrift.yml")

    assert "jira" in str(error_info.value)


def test_no_jira_settings_mean_jira_is_not_used(monkeypatch):
    set_jira_settings(monkeypatch, base_url=None, email=None, api_token=None)

    assert config.read_optional_jira_settings() is None


def test_some_jira_settings_without_the_rest_are_a_mistake(monkeypatch):
    set_jira_settings(monkeypatch, api_token=None)

    with pytest.raises(ValueError, match="PRDRIFT_JIRA_API_TOKEN missing"):
        config.read_optional_jira_settings()


def test_all_jira_settings_give_the_settings(monkeypatch):
    set_jira_settings(monkeypatch)

    jira_settings = config.read_optional_jira_settings()

    assert jira_settings is not None
    assert jira_settings.email == "a@b.c"


# --- PRDRIFT_CHUNKS_PER_REQUIREMENT ---


def test_chunks_per_requirement_defaults_to_20(monkeypatch):
    monkeypatch.delenv("PRDRIFT_CHUNKS_PER_REQUIREMENT", raising=False)

    assert config.read_chunks_per_requirement() == 20


@pytest.mark.parametrize(("value", "expected"), [("1", 1), ("5", 5), ("45", 45)])
def test_chunks_per_requirement_reads_a_whole_number(monkeypatch, value, expected):
    monkeypatch.setenv("PRDRIFT_CHUNKS_PER_REQUIREMENT", value)

    assert config.read_chunks_per_requirement() == expected


@pytest.mark.parametrize(
    "bad_value", ["0", "46", "-5", "twenty", "2.5", " 20", "+20", "2_0", "\u00b2"]
)
def test_bad_chunks_per_requirement_raises_naming_the_variable(monkeypatch, bad_value):
    monkeypatch.setenv("PRDRIFT_CHUNKS_PER_REQUIREMENT", bad_value)

    with pytest.raises(ValueError, match="PRDRIFT_CHUNKS_PER_REQUIREMENT must be a whole number"):
        config.read_chunks_per_requirement()
