"""Rules from CLAUDE.md and ARCHITECTURE.md that code review alone would not keep."""

import ast
from pathlib import Path

SOURCE_DIR = Path(__file__).parents[2] / "src" / "prdrift"
# The only module allowed to call a client directly (rule 5: every LLM call is accounted).
ACCOUNTING_MODULE = SOURCE_DIR / "application" / "accounting.py"


def find_ask_for_json_calls(path: Path) -> list[int]:
    """Return the line numbers of every '<something>.ask_for_json(...)' call in a Python file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "ask_for_json"
    ]


def test_only_the_accounting_wrapper_calls_an_llm_client():
    calls_outside_wrapper = []
    for path in sorted(SOURCE_DIR.rglob("*.py")):
        if path == ACCOUNTING_MODULE:
            continue
        for line_number in find_ask_for_json_calls(path):
            calls_outside_wrapper.append(f"{path.relative_to(SOURCE_DIR)}:{line_number}")

    assert calls_outside_wrapper == []


def test_the_wrapper_itself_is_found_by_the_check():
    # Guards the test above: if the search broke, it would pass on any code.
    assert find_ask_for_json_calls(ACCOUNTING_MODULE) != []


# PyYAML functions that can build any Python object from the file, and so run code from it.
UNSAFE_YAML_FUNCTIONS = {"load", "load_all", "full_load", "full_load_all", "unsafe_load"}


def find_unsafe_yaml_uses(path: Path) -> list[int]:
    """Return the line numbers of 'yaml.load(...)'-like uses and 'from yaml import load'."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    line_numbers = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "yaml"
            and node.attr in UNSAFE_YAML_FUNCTIONS
        ):
            line_numbers.append(node.lineno)
        if (
            isinstance(node, ast.ImportFrom)
            and node.module == "yaml"
            and any(alias.name in UNSAFE_YAML_FUNCTIONS for alias in node.names)
        ):
            line_numbers.append(node.lineno)
    # ast.walk visits the tree level by level, not line by line.
    return sorted(line_numbers)


def test_yaml_is_read_only_with_safe_load():
    # .prdrift.yml comes from the client's repository (rule 4): yaml.load could run its code.
    unsafe_uses = []
    for path in sorted(SOURCE_DIR.rglob("*.py")):
        for line_number in find_unsafe_yaml_uses(path):
            unsafe_uses.append(f"{path.relative_to(SOURCE_DIR)}:{line_number}")

    assert unsafe_uses == []


# Modules with endpoints. app.py may read config (logging, startup check), the endpoints may not.
API_ROUTER_MODULES = [
    SOURCE_DIR / "entrypoints" / "api" / file_name
    for file_name in ("health.py", "checks.py", "webhooks.py")
]


def find_config_imports(path: Path) -> list[int]:
    """Return the line numbers where a Python file imports prdrift.config in any form."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    line_numbers = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            # "from prdrift.config import X" or "from prdrift import config".
            imported_names = [alias.name for alias in node.names]
            if node.module == "prdrift.config" or (
                node.module == "prdrift" and "config" in imported_names
            ):
                line_numbers.append(node.lineno)
        # "import prdrift.config".
        elif isinstance(node, ast.Import) and any(
            alias.name == "prdrift.config" for alias in node.names
        ):
            line_numbers.append(node.lineno)
    return sorted(line_numbers)


def test_api_endpoints_do_not_read_config():
    # Endpoints get settings through Depends (dependencies.py): a value read from config directly
    # would ignore app.dependency_overrides, and tests would silently check the real setting.
    config_imports = []
    for path in API_ROUTER_MODULES:
        # A renamed module must fail here, not make the check pass on nothing.
        assert path.is_file(), f"{path.name} is gone: update API_ROUTER_MODULES"
        for line_number in find_config_imports(path):
            config_imports.append(f"{path.relative_to(SOURCE_DIR)}:{line_number}")

    assert config_imports == []


def test_the_config_import_check_finds_every_import_form(tmp_path):
    # Guards the test above: if the search broke, it would pass on any code.
    sample_path = tmp_path / "sample.py"
    sample_path.write_text(
        "from prdrift import config\nimport prdrift.config\nfrom prdrift.config import DATA_DIR\n",
        encoding="utf-8",
    )

    assert find_config_imports(sample_path) == [1, 2, 3]


def test_the_unsafe_yaml_check_finds_yaml_load(tmp_path):
    # Guards the test above: if the search broke, it would pass on any code.
    sample_path = tmp_path / "sample.py"
    sample_path.write_text(
        "import yaml\nyaml.load(text)\nfrom yaml import load\n", encoding="utf-8"
    )

    assert find_unsafe_yaml_uses(sample_path) == [2, 3]


APPLICATION_DIR = SOURCE_DIR / "application"


def find_adapter_imports(path: Path) -> list[int]:
    """Return the line numbers where a Python file imports prdrift.adapters in any form."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    line_numbers = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module is not None:
            # "from prdrift.adapters.x import y" or "from prdrift import adapters".
            imported_names = [alias.name for alias in node.names]
            if node.module.startswith("prdrift.adapters") or (
                node.module == "prdrift" and "adapters" in imported_names
            ):
                line_numbers.append(node.lineno)
        # "import prdrift.adapters.x".
        elif isinstance(node, ast.Import) and any(
            alias.name.startswith("prdrift.adapters") for alias in node.names
        ):
            line_numbers.append(node.lineno)
    return sorted(line_numbers)


def test_application_does_not_import_adapters():
    # Dependency rule (ARCHITECTURE §4): application/ names what it needs as ports and plain
    # function types; the entry points pass the adapters in.
    adapter_imports = []
    for path in sorted(APPLICATION_DIR.rglob("*.py")):
        for line_number in find_adapter_imports(path):
            adapter_imports.append(f"{path.relative_to(SOURCE_DIR)}:{line_number}")

    assert adapter_imports == []


def test_the_adapter_import_check_finds_every_import_form(tmp_path):
    # Guards the test above: if the search broke, it would pass on any code.
    sample_path = tmp_path / "sample.py"
    sample_path.write_text(
        "from prdrift import adapters\n"
        "import prdrift.adapters.storage.local_files\n"
        "from prdrift.adapters.storage.local_files import LocalFileStore\n"
        "from prdrift.application import accounting\n",
        encoding="utf-8",
    )

    assert find_adapter_imports(sample_path) == [1, 2, 3]
