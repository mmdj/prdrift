"""The code chunker port: a function that cuts one source file into chunks (PRD F-10).

The application asks only for chunks; how a file is parsed (tree-sitter, its grammars and their
cache, ADR-0008) stays in prdrift.adapters.retrieval.tree_sitter_chunker, which gives the default
function, chunk_source_file().
"""

from collections.abc import Callable

from prdrift.domain.code_chunks import CodeChunk

# Takes the file's path in the repository and its text, returns its chunks in file order. It never
# raises for a language it cannot parse: such a file is cut into windows of lines instead.
CodeChunker = Callable[[str, str], list[CodeChunk]]
