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
