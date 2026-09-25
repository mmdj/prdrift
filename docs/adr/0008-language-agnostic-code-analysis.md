# ADR-0008 — Language-agnostic code analysis with tree-sitter

**Date:** 2026-09-24 · **Status:** accepted · **PRD:** 2.3.0

## Context

PRD 2.0–2.2 limited structural code analysis to Python via the standard-library `ast` module and
treated other languages as plain text. The reason was pedagogical (`ast` is built in and simple),
not a product one. The owner rejected the limit: client repositories are written in any language,
the owner's own background is C#, C++, Java and Kotlin, and one of the two realistic eval sources
(Kubernetes KEPs) is Go.

Structural analysis matters in three places: chunking code by function/class for retrieval (F-10),
structural skip by touched symbols (F-11), and quoting diff lines inside a named function (F-09).
None of them needs type information or cross-file resolution — only a syntax tree with named
definitions and line ranges.

## Decision

1. Use **tree-sitter** (incremental parser with grammars for 100+ languages; Python bindings
   `tree-sitter` + `tree-sitter-language-pack`) for all languages, including Python. `ast` is not
   used in the product.
2. One generic chunker: walk the tree, cut at definition nodes (functions, methods, classes,
   interfaces, structs) up to a token budget, fall back to line windows for unknown node kinds or
   files without a grammar. Language-specific node names live in one mapping table, not in code
   branches.
3. Language is detected from the file extension (with a grammar lookup); unknown → plain text.
4. Eval sets: Python (PEPs ↔ CPython) and Go (KEPs ↔ Kubernetes PRs); a C# set is optional.
5. Out of scope: type resolution, call graphs, cross-file references (would need language servers
   or stack graphs; not needed at the single-PR level).
6. Generated automated tests remain Python/pytest-only in the prototype (F-31): that limit comes
   from per-language test frameworks, not from parsing.

## Consequences

- Industry-standard approach (used by code-search and AI coding tools for repository maps and
  chunking); LlamaIndex `CodeSplitter` is also tree-sitter based — a natural comparison in week 10.
- Slightly more learning at week 9 than `ast` (tree-sitter queries and node types), offset by
  one mechanism for every language.
- Retrieval quality must be measured per language in the eval report.
