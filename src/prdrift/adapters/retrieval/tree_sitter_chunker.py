"""Cuts a source file into functions, classes and methods with tree-sitter, for any language.

tree-sitter builds a syntax tree from a grammar of the language (ADR-0008). The grammars are
native libraries that tree-sitter-language-pack downloads; PRDrift downloads them once, before any
run, with scripts/download_grammars.py, and a run only reads them from the local cache. So a check
never fetches code from the network, and a language that was not downloaded is cut into windows
of lines with a warning instead.

The node names of each language live in one table, DEFINITION_KINDS, not in code branches: a new
language is a new row there and a new name in GRAMMAR_LANGUAGES.
"""

import logging
from dataclasses import dataclass
from functools import cache

from tree_sitter import Language, Node, Parser
from tree_sitter_language_pack import Error as LanguagePackError
from tree_sitter_language_pack import Pack, detect_language_from_path

from prdrift.domain.code_chunks import (
    DEFAULT_WINDOW_LINES,
    DEFAULT_WINDOW_OVERLAP_LINES,
    ChunkKind,
    CodeChunk,
    has_letter_or_digit,
    split_into_line_windows,
    split_into_lines,
    split_long_chunks,
    trim_blank_lines,
)

logger = logging.getLogger(__name__)

# The default embedding model, bge-m3, reads up to 8192 tokens (ADR-0022). One character is at most
# about one token, so 4000 characters always fit, with room left; and shorter chunks are faster to
# embed on the CPU and point to a smaller piece of code.
DEFAULT_MAX_CHUNK_CHARACTERS = 4000

# "function" becomes "method" inside a class. Classes are searched for nested definitions;
# functions are not: a function defined inside another one, or a callback, stays part of it.
JAVASCRIPT_DEFINITIONS: dict[str, ChunkKind] = {
    "function_declaration": "function",
    "generator_function_declaration": "function",
    "class_declaration": "class",
    # A class without a name, as in "export default class { ... }".
    "class": "class",
    "method_definition": "function",
    # const total = (items) => ...; it counts only when its value is a function, see below.
    "variable_declarator": "function",
}
TYPESCRIPT_DEFINITIONS: dict[str, ChunkKind] = {
    **JAVASCRIPT_DEFINITIONS,
    "abstract_class_declaration": "class",
    "interface_declaration": "class",
    "enum_declaration": "class",
}
DEFINITION_KINDS: dict[str, dict[str, ChunkKind]] = {
    "python": {
        "function_definition": "function",
        "class_definition": "class",
    },
    "csharp": {
        "class_declaration": "class",
        "interface_declaration": "class",
        "struct_declaration": "class",
        "record_declaration": "class",
        "enum_declaration": "class",
        "method_declaration": "function",
        "constructor_declaration": "function",
        "destructor_declaration": "function",
        "operator_declaration": "function",
    },
    "java": {
        "class_declaration": "class",
        "interface_declaration": "class",
        "record_declaration": "class",
        "enum_declaration": "class",
        "annotation_type_declaration": "class",
        "method_declaration": "function",
        "constructor_declaration": "function",
    },
    "go": {
        "function_declaration": "function",
        # A Go method is declared outside its type, so it is a method by its node name.
        "method_declaration": "method",
        "type_spec": "class",
    },
    "javascript": JAVASCRIPT_DEFINITIONS,
    "typescript": TYPESCRIPT_DEFINITIONS,
    "tsx": TYPESCRIPT_DEFINITIONS,
}
# The grammars scripts/download_grammars.py downloads: exactly the languages of the table.
GRAMMAR_LANGUAGES = sorted(DEFINITION_KINDS)

# A variable_declarator is a definition only when its value is one of these.
FUNCTION_VALUE_TYPES = {"arrow_function", "function_expression", "function", "generator_function"}

# Nodes around a definition that belong to it: Python decorators, "export", "const ... =", Go's
# "type". The chunk starts at such a node when the definition is the only thing in it.
WRAPPER_TYPES = {
    "decorated_definition",
    "export_statement",
    "lexical_declaration",
    "variable_declaration",
    "type_declaration",
}
# Children of a wrapper that do not make it hold a second thing.
WRAPPER_DECORATION_TYPES = {"decorator", "comment"}

# A name for a definition without one, such as "export default class { ... }".
ANONYMOUS_NAME = "anonymous"


@dataclass(frozen=True)
class Definition:
    """A function, class or method found in the tree, before it becomes a chunk."""

    qualified_name: str
    kind: ChunkKind
    # Rows count from 0, as in tree-sitter; both are included.
    start_row: int
    end_row: int
    # How many classes enclose it; an inner definition owns its lines, not the outer one.
    depth: int


@cache
def get_grammar_pack() -> Pack:
    """Return the language pack, which reads grammars from its cache folder."""
    return Pack.new()


@cache
def load_cached_grammar(language_name: str) -> Language | None:
    """Return the grammar from the local cache, or None with one warning when it cannot be loaded.

    Cached per language, so a missing grammar is reported once per process, not once per file.
    Every error of the pack is caught, not only a cache miss: a broken file or a locked cache must
    not stop a check, whose files are then cut into windows.
    """
    try:
        grammar: Language = get_grammar_pack().language_cache_only(language_name)
    except LanguagePackError as error:
        logger.warning(
            "No %s grammar loaded from the local cache (%s): its files are cut into windows of "
            "lines. Download the grammars with: uv run python scripts/download_grammars.py",
            language_name,
            error,
        )
        return None
    return grammar


def download_grammars() -> int:
    """Download the grammars of GRAMMAR_LANGUAGES; return how many of them the cache now holds."""
    return get_grammar_pack().download(GRAMMAR_LANGUAGES)


def chunk_source_file(
    path: str,
    text: str,
    max_chunk_characters: int = DEFAULT_MAX_CHUNK_CHARACTERS,
    max_search_text_bytes: int | None = None,
) -> list[CodeChunk]:
    """Return the chunks of one source file in file order; never raises for any language or text.

    A known language is cut at its functions, classes and methods. A file in a language without a
    grammar or a row in DEFINITION_KINDS, or text with a syntax error, is cut into windows of
    lines. Every chunk is at most max_chunk_characters long; with max_search_text_bytes (the
    embedder's max_text_bytes) its search text with the header line fits that many UTF-8 bytes.
    """
    # The pack reads the path as UTF-8; a lone surrogate (a byte git could not decode) would make
    # that raise, so it becomes "?" first. Only the suffix matters here.
    language_name = detect_language_from_path(
        path.encode("utf-8", errors="replace").decode("utf-8")
    )
    chunks = None
    if language_name in DEFINITION_KINDS:
        chunks = cut_at_definitions(path, text, language_name)
    if chunks is None:
        chunks = split_into_line_windows(
            path, text, DEFAULT_WINDOW_LINES, DEFAULT_WINDOW_OVERLAP_LINES
        )
    return split_long_chunks(chunks, max_chunk_characters, max_search_text_bytes)


def cut_at_definitions(path: str, text: str, language_name: str) -> list[CodeChunk] | None:
    """Return the chunks of a parsed file, or None when it cannot be parsed."""
    grammar = load_cached_grammar(language_name)
    if grammar is None:
        return None
    lines = split_into_lines(text)
    # Lone surrogates (bytes git could not decode) become "?": rows stay the same, and rows are
    # all the chunker reads from the tree.
    source = "\n".join(lines).encode("utf-8", errors="replace")
    tree = Parser(grammar).parse(source)
    if tree.root_node.has_error:
        # tree-sitter still builds a tree around a syntax error, but its definitions may be cut in
        # the wrong places; windows are a safer guess.
        logger.info("%s: syntax error, cut into windows of lines", path)
        return None
    definitions = find_definitions(tree.root_node, source, DEFINITION_KINDS[language_name])
    return group_lines_by_owner(path, lines, definitions)


def find_definitions(root: Node, source: bytes, kinds: dict[str, ChunkKind]) -> list[Definition]:
    """Return every definition of the tree that is not inside a function.

    The walk uses its own stack, not recursion: a deeply nested tree cannot hit Python's recursion
    limit.
    """
    definitions = []
    # Each item: a node, the names of the classes around it.
    stack: list[tuple[Node, tuple[str, ...]]] = [(root, ())]
    while stack:
        node, class_names = stack.pop()
        kind = find_definition_kind(node, kinds)
        if kind is None:
            stack.extend((child, class_names) for child in reversed(node.named_children))
            continue
        name = read_name(node)
        if kind == "function" and class_names:
            kind = "method"
        start_row, end_row = find_row_range(node, source)
        definitions.append(
            Definition(
                qualified_name=".".join((*class_names, name)),
                kind=kind,
                start_row=start_row,
                end_row=end_row,
                depth=len(class_names),
            )
        )
        if kind == "class":
            inner_class_names = (*class_names, name)
            stack.extend((child, inner_class_names) for child in reversed(node.named_children))
    return definitions


def find_definition_kind(node: Node, kinds: dict[str, ChunkKind]) -> ChunkKind | None:
    """Return the kind of a definition node, or None when the node is not a definition."""
    kind = kinds.get(node.type)
    if node.type == "variable_declarator":
        value = node.child_by_field_name("value")
        if value is None or value.type not in FUNCTION_VALUE_TYPES:
            return None
    return kind


def read_name(node: Node) -> str:
    """Return the name of a definition, or ANONYMOUS_NAME when it has none."""
    name_node = node.child_by_field_name("name")
    if name_node is None or name_node.text is None:
        return ANONYMOUS_NAME
    return name_node.text.decode("utf-8", errors="replace")


def find_row_range(node: Node, source: bytes) -> tuple[int, int]:
    """Return the first and last row of a definition with its wrappers and the comments above it."""
    outer = node
    while outer.parent is not None and is_single_definition_wrapper(outer.parent):
        outer = outer.parent
    start_row = outer.start_point.row
    comment = outer.prev_named_sibling
    while (
        comment is not None
        and "comment" in comment.type
        and comment.end_point.row >= start_row - 1
        and starts_its_line(comment, source)
    ):
        start_row = comment.start_point.row
        comment = comment.prev_named_sibling
    return start_row, find_end_row(outer)


def is_single_definition_wrapper(node: Node) -> bool:
    """Return True when the node wraps exactly one definition, such as a decorated function."""
    if node.type not in WRAPPER_TYPES:
        return False
    contents = [
        child for child in node.named_children if child.type not in WRAPPER_DECORATION_TYPES
    ]
    return len(contents) == 1


def starts_its_line(node: Node, source: bytes) -> bool:
    """Return True when only spaces stand before the node on its line.

    A comment at the end of a code line ("x = 1  # total") belongs to that line, not to the
    definition below it.
    """
    line_start_byte = node.start_byte - node.start_point.column
    return not source[line_start_byte : node.start_byte].strip()


def find_end_row(node: Node) -> int:
    """Return the last row that holds a character of the node.

    A node that ends with its line end stops at column 0 of the next row, which holds none of it.
    No grammar of DEFINITION_KINDS ends a definition so today; the guard keeps a grammar added
    later from giving its definition the first line of the next one.
    """
    end = node.end_point
    if end.column == 0 and end.row > node.start_point.row:
        return end.row - 1
    return end.row


def group_lines_by_owner(
    path: str, lines: list[str], definitions: list[Definition]
) -> list[CodeChunk]:
    """Return one chunk per run of lines that share the innermost definition around them.

    A method is one chunk; the lines of its class outside every method (the class line, fields,
    the docstring) are chunks named by the class; code outside every definition is "top_level".
    So no line is embedded twice, and every chunk is one unbroken range of lines. A line holds one
    owner only: with two definitions on one line (minified code) the later one names it.
    """
    # owners[row] is the index of the innermost definition on that row, or None.
    owners: list[int | None] = [None] * len(lines)
    # Outer definitions first, so an inner one overwrites the rows it holds.
    for index in sorted(range(len(definitions)), key=lambda index: definitions[index].depth):
        definition = definitions[index]
        for row in range(definition.start_row, min(definition.end_row, len(lines) - 1) + 1):
            owners[row] = index

    chunks = []
    run_start = 0
    for row in range(1, len(lines) + 1):
        if row < len(lines) and owners[row] == owners[run_start]:
            continue
        chunk = make_chunk(path, lines, run_start, row - 1, owners[run_start], definitions)
        if chunk is not None:
            chunks.append(chunk)
        run_start = row
    return chunks


def make_chunk(
    path: str,
    lines: list[str],
    start_row: int,
    end_row: int,
    owner: int | None,
    definitions: list[Definition],
) -> CodeChunk | None:
    """Return the chunk of rows start_row..end_row without blank edge lines, or None if no code."""
    start_row, end_row = trim_blank_lines(lines, start_row, end_row)
    text = "\n".join(lines[start_row : end_row + 1])
    if not has_letter_or_digit(text):
        return None
    if owner is None:
        symbol_name = None
        kind: ChunkKind = "top_level"
    else:
        symbol_name = definitions[owner].qualified_name
        kind = definitions[owner].kind
    return CodeChunk(
        path=path,
        symbol_name=symbol_name,
        kind=kind,
        start_line=start_row + 1,
        end_line=end_row + 1,
        text=text,
    )
