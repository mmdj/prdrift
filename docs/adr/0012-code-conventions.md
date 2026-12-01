# ADR-0012 — Code conventions: readable for reviewers, idiomatic Python

**Date:** 2026-10-01 · **Status:** accepted · **PRD:** no change · **Amended by:** ADR-0013 (rule 6)

## Context

The repository is also the owner's portfolio: hiring reviewers will read it to decide on an offer.
Code written in weeks 2–3 was explainable but beginner-styled: short or vague names (`gate`, `req`,
`bad_ids`, `ENV`), loops with flags where a standard idiom exists, `print` for diagnostics, a CLI
that crashed with `IndexError` without an argument, and a typo in `PRDRIFT_ENV` silently changing
behaviour. Readers are international teams, so English must stay plain.

## Decision

1. **Names say what a thing is or does.** Modules by responsibility (`domain/grounding.py`, not
   `gate.py`); functions start with a verb (`find_ungrounded_ids`, `is_quote_in_source`); booleans
   read as questions (`is_`, `has_`); no abbreviations except standard ones (`id`, `llm`, `json`,
   `prd`). Loop variables are full nouns (`requirement`, not `req`).
2. **Plain English** in names, docstrings and comments (B1 level, short sentences). Comments explain
   *why*, not what the line already says.
3. **Idiomatic, not clever.** Use standard idioms a reviewer expects — comprehensions, `any()` /
   `all()`, `enumerate`, `str.join`, f-strings, `pathlib` — when the line reads as one plain
   sentence. No nested comprehensions, no tricks that need a comment to decode.
4. **Every public function** has type hints and a one-line docstring; `dict[str, Any]`, not bare
   `dict`.
5. **Diagnostics through `logging`, never `print`.** `print` is only for the program's real output.
   `config.configure_logging()` sets our `prdrift` loggers to `DEBUG` in development and `WARNING` in
   production; third-party libraries stay at `WARNING`.
6. **Fail fast on bad input:** invalid configuration raises at import (since ADR-0013: before its
   first use; at import only for values every program uses); a CLI without the required
   argument prints usage to stderr and exits with code 2.
7. **Entry points are `main()` functions** called under `if __name__ == "__main__":`.
8. **Tooling:** `ruff check` and `ruff format` clean on the whole repository before every commit.
   Type hints are checked by mypy (`uv run mypy`), strict in `domain/` and `application/`.

## Consequences

- `domain/gate.py` is renamed `domain/grounding.py` (ARCHITECTURE §4). The PRD keeps the concept
  name "quality gate"; the gate step (B8) will call functions from `grounding.py`.
- Rule 8 of `CLAUDE.md` changes from "no clever one-liners" to these conventions.
- Slightly more idioms for the owner to learn; each is explained when first used.
