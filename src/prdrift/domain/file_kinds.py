"""Which requirements a file PRDrift never read can hold, told by its path alone (ADR-0015).

An image never implements a rate limit and a compiled library is not where a feature is written,
so a PR that adds one must still report the limit it forgot. The table below names the files that
clearly cannot hold a rule. Any other file, unknown types included, may hold every requirement:
a wrong MISSING reports drift that is not there, which is worse than asking a person to look.

The table never decides what the check reads: that is the noise filter (domain/diff.py).
Pure functions, no I/O.
"""

from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import get_args

from prdrift.domain.diff import find_noise_reason
from prdrift.domain.models import Category

EVERY_CATEGORY: frozenset[Category] = frozenset(get_args(Category))
NO_CATEGORY: frozenset[Category] = frozenset()


@dataclass(frozen=True)
class FileKind:
    """One row of the table: how to recognise the files and which requirements they can hold."""

    # Patterns of the lower-case file name; one match is enough.
    name_patterns: tuple[str, ...]
    categories: frozenset[Category]
    # When set, the file must also lie in one of these folders, at any depth.
    folders: frozenset[str] = frozenset()


# The first matching row wins. Left out on purpose, because a rule may live there: .md (AI
# products keep their prompts in it), .txt (robots.txt), .css ("a title takes at most two lines"),
# .json, .yaml, .csv and .sql (numbers), scenes and prefabs (numbers and the method a button
# calls), .mat (MATLAB keeps data in it, not only Unity its materials), .pem and .crt (security).
FILE_KINDS = (
    # Compiled code and packages: their source is what implements a requirement.
    FileKind(
        name_patterns=(
            "*.exe", "*.dll", "*.so", "*.dylib", "*.a", "*.o", "*.lib", "*.pdb", "*.class",
            "*.pyc", "*.pyd", "*.wasm", "*.jar", "*.war", "*.aar", "*.whl", "*.egg", "*.nupkg",
            "*.apk", "*.aab", "*.ipa", "*.msi", "*.deb", "*.rpm", "*.dmg", "*.iso",
        ),
        categories=NO_CATEGORY,
    ),
    # Archives: packed data (rates.csv.gz) may be what a data requirement asks for.
    FileKind(
        name_patterns=(
            "*.zip", "*.tar", "*.gz", "*.tgz", "*.bz2", "*.xz", "*.zst", "*.7z", "*.rar",
            "*.unitypackage",
        ),
        categories=frozenset({"data"}),
    ),
    # Lock files and recorded test output that the noise filter does not know.
    FileKind(
        name_patterns=(
            "npm-shrinkwrap.json", "bun.lockb", "go.work.sum", "package.resolved",
            "gradle.lockfile", "*.snap",
        ),
        categories=NO_CATEGORY,
    ),
    # Settings of editors, systems and engines about the files themselves, logs and leftovers.
    FileKind(
        name_patterns=(
            "*.meta", "*.suo", "*.iml", "*.xcuserstate", ".ds_store", "thumbs.db", "*.log",
            "*.tmp", "*.bak", "*.swp", "*.orig", "*.rej",
        ),
        categories=NO_CATEGORY,
    ),
    FileKind(
        name_patterns=("*",), categories=NO_CATEGORY, folders=frozenset({".idea", ".vscode"})
    ),
    # Files about the repository, not about the product.
    FileKind(
        name_patterns=(
            ".gitignore", ".gitattributes", ".gitkeep", ".mailmap", ".editorconfig",
            ".dockerignore", "codeowners",
        ),
        categories=NO_CATEGORY,
    ),
    # Tests check a requirement and never implement it. "other": "the module has unit tests".
    FileKind(
        name_patterns=(
            "*_test.go", "*.test.[jt]s", "*.test.[jt]sx", "*.test.[cm][jt]s", "*.spec.[jt]s",
            "*.spec.[jt]sx", "*.spec.[cm][jt]s",
        ),
        categories=frozenset({"other"}),
    ),
    FileKind(
        name_patterns=("*",), categories=frozenset({"other"}), folders=frozenset({"__tests__"})
    ),
    # The name alone is not enough in Python: test_results.py may be a lab feature.
    FileKind(
        name_patterns=("test_*.py", "*_test.py", "conftest.py"),
        categories=frozenset({"other"}),
        folders=frozenset({"test", "tests"}),
    ),
    # Project documents, by full name: readme_builder.py and license.py are code.
    FileKind(
        name_patterns=(
            "readme", "readme.md", "readme.*.md", "readme.txt", "changelog", "changelog.md",
            "changelog.txt", "contributing", "contributing.md", "license", "license.md",
            "license.txt", "notice", "notice.md", "notice.txt", "authors", "authors.md",
            "authors.txt", "*.rst", "*.adoc",
        ),
        categories=frozenset({"other"}),
    ),
    # Office documents.
    FileKind(
        name_patterns=("*.pdf", "*.doc", "*.docx", "*.ppt", "*.pptx"),
        categories=frozenset({"data", "other"}),
    ),
    # Pictures, fonts and design files; engine files that hold looks only.
    FileKind(
        name_patterns=(
            "*.png", "*.jpg", "*.jpeg", "*.gif", "*.bmp", "*.ico", "*.webp", "*.avif", "*.tif",
            "*.tiff", "*.svg", "*.psd", "*.tga", "*.exr", "*.hdr", "*.ttf", "*.otf", "*.woff",
            "*.woff2", "*.eot", "*.sketch", "*.fig", "*.xd", "*.mask", "*.spriteatlas",
            "*.lighting",
        ),
        categories=frozenset({"ui", "other"}),
    ),
    # Sound, video and 3D models.
    FileKind(
        name_patterns=(
            "*.mp3", "*.wav", "*.ogg", "*.flac", "*.m4a", "*.mp4", "*.mov", "*.avi", "*.webm",
            "*.fbx", "*.blend", "*.obj", "*.glb", "*.gltf", "*.stl",
        ),
        categories=frozenset({"ui", "other"}),
    ),
    # Translations.
    FileKind(
        name_patterns=(
            "*.po", "*.pot", "*.mo", "*.strings", "*.xliff", "*.xlf", "*.arb", "*.resx",
        ),
        categories=frozenset({"ui", "data", "other"}),
    ),
)  # fmt: skip


def find_holdable_categories(file_path: str) -> frozenset[Category]:
    """Return the categories of requirements that a file with this path can implement."""
    if find_noise_reason(file_path) in ("lock_file", "generated_file"):
        return NO_CATEGORY
    path = PurePosixPath(file_path.lower())
    folders = path.parts[:-1]
    for file_kind in FILE_KINDS:
        if file_kind.folders and file_kind.folders.isdisjoint(folders):
            continue
        if any(fnmatchcase(path.name, pattern) for pattern in file_kind.name_patterns):
            return file_kind.categories
    return EVERY_CATEGORY
