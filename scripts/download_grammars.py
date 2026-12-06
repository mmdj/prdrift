"""Download the tree-sitter grammars the code chunker uses, once, before any check runs.

tree-sitter-language-pack ships without grammars and would otherwise download one the first time
it meets a language, from the middle of a PR check. The chunker reads grammars only from the local
cache (adapters/retrieval/tree_sitter_chunker.py), so run this after "uv sync", in CI and in an
image build. The pack checks each file against its sha256, which comes from the same server:
it catches a broken download, not a replaced release; the exact version in uv.lock is the
control for that.

Usage: uv run python scripts/download_grammars.py
"""

import sys

from tree_sitter_language_pack import Error as LanguagePackError

from prdrift.adapters.retrieval.tree_sitter_chunker import (
    GRAMMAR_LANGUAGES,
    download_grammars,
    get_grammar_pack,
)


def main() -> int:
    """Download the grammars; print where they are, or one error line with exit code 1."""
    try:
        download_grammars()
    except LanguagePackError as error:
        print(f"Grammar download failed: {error}", file=sys.stderr)
        return 1
    pack = get_grammar_pack()
    missing = sorted(set(GRAMMAR_LANGUAGES) - set(pack.downloaded_languages()))
    if missing:
        print(f"Grammars still missing after the download: {', '.join(missing)}", file=sys.stderr)
        return 1
    print(f"Grammars ready in {pack.cache_dir()}: {', '.join(GRAMMAR_LANGUAGES)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
