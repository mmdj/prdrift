"""Which requirements an unread file can hold, told by its path (ADR-0015)."""

import pytest

from prdrift.domain.file_kinds import (
    EVERY_CATEGORY,
    FILE_KINDS,
    NO_CATEGORY,
    find_holdable_categories,
)


@pytest.mark.parametrize(
    "path",
    [
        "bin/app.exe",
        "libs/core.dll",
        "BUILD/APP.EXE",
        "yarn.lock",
        "web/package-lock.json",
        "ios/Package.resolved",
        "api/orders_pb2.py",
        "static/app.min.js",
        "ui/__snapshots__/button.test.tsx.snap",
        "Assets/Shop.prefab.meta",
        ".idea/workspace.xml",
        "web/.vscode/settings.json",
        "run.log",
        "src/cap.py.orig",
        ".gitignore",
        ".github/CODEOWNERS",
        ".DS_Store",
    ],
)
def test_a_file_that_holds_no_requirement(path: str):
    assert find_holdable_categories(path) == NO_CATEGORY


@pytest.mark.parametrize(
    "path",
    [
        "tests/unit/test_cap.py",
        "tests/cap_test.py",
        "tests/conftest.py",
        "pkg/cap_test.go",
        "src/app.test.ts",
        "src/app.spec.jsx",
        "src/app.test.mjs",
        "src/__tests__/app.js",
        "README.md",
        "README",
        "README.he.md",
        "docs/CHANGELOG.md",
        "LICENSE",
        "docs/index.rst",
    ],
)
def test_tests_and_project_documents_hold_only_other(path: str):
    assert find_holdable_categories(path) == {"other"}


@pytest.mark.parametrize(
    ("path", "categories"),
    [
        ("data/rates.csv.gz", {"data"}),
        ("dist/data.tar.gz", {"data"}),
        ("docs/terms.pdf", {"data", "other"}),
        ("static/logo.png", {"ui", "other"}),
        ("static/LOGO.PNG", {"ui", "other"}),
        ("static\\logo.png", {"ui", "other"}),
        ("static/\u05dc\u05d5\u05d2\u05d5 1.svg", {"ui", "other"}),
        ("fonts/main.woff2", {"ui", "other"}),
        ("Assets/icons.spriteatlas", {"ui", "other"}),
        ("sounds/win.mp3", {"ui", "other"}),
        ("models/chair.glb", {"ui", "other"}),
        ("locale/he/messages.po", {"ui", "data", "other"}),
    ],
)
def test_a_file_that_holds_some_requirements(path: str, categories: set[str]):
    assert find_holdable_categories(path) == categories


@pytest.mark.parametrize(
    "path",
    [
        "src/cap.py",
        "prompts/check_pr/v1.md",
        "static/robots.txt",
        "static/title.css",
        "config/limits.json",
        "config/limits.yaml",
        "data/rates.csv",
        "db/limits.sql",
        "Assets/Shop.prefab",
        "Assets/Main.unity",
        "Assets/Prices.asset",
        "Assets/Open.anim",
        "data/scan.mat",
        "certs/server.pem",
        "Dockerfile",
        "models/risk.onnx",
        # An unknown type and no type at all.
        "data/blob.xyz",
        "bin/run",
    ],
)
def test_a_file_that_may_hold_a_rule_counts_for_every_requirement(path: str):
    assert find_holdable_categories(path) == EVERY_CATEGORY


@pytest.mark.parametrize(
    "path",
    [
        # "test" as a word of the product, not a test.
        "src/lab/test_results.py",
        "src/lab/blood_test.py",
        "src/tests/results.py",
        "src/latest.py",
        "contests/test_rules.py",
        "api/openapi.spec.yaml",
        # Code named like a document.
        "src/license.py",
        "src/readme_builder.py",
        "src/notice.tsx",
        # A folder name inside a file name or a longer folder name.
        "src/my.idea/plan.py",
        "src/app.exe.py",
    ],
)
def test_a_name_that_only_looks_like_another_kind_is_code(path: str):
    assert find_holdable_categories(path) == EVERY_CATEGORY


def test_every_pattern_is_lower_case_and_stands_in_one_row():
    # Names are compared in lower case, so a pattern with a capital letter would never match.
    patterns = [pattern for file_kind in FILE_KINDS for pattern in file_kind.name_patterns]

    assert patterns == [pattern.lower() for pattern in patterns]
    named_patterns = [pattern for pattern in patterns if pattern != "*"]
    assert len(named_patterns) == len(set(named_patterns))
