# PRDrift — rules for AI assistants

Formerly "Drift Detector" (renamed 2026-09-25, ADR-0009).

Read before writing code or docs in this repository.

## Sources of truth

- `docs/PRD.md` — what and why (canonical, English). `docs/PRD.ru.md` — synced Russian copy.
- `docs/ARCHITECTURE.md` — target architecture and where each piece of code lives.
- `docs/FLOW.md` — the flow as built today (Mermaid, file by file).
- `docs/adr/` — accepted decisions. ADR-0003 (cost layer) overrides older proposals in `docs/adr/sources/`.
- Schedule: `../PLAN_30_weeks.md`; current week: `../../progress_log.md`.

## Hard rules

0. **Never commit or push without the owner's explicit permission** (see the root `CLAUDE.md`):
   propose a one-line message without a Claude co-author line and ask who commits.
1. **Follow ARCHITECTURE.md.** New code goes to the location given in §4/§10 for the current
   milestone. Respect the dependency rule: `domain` has no I/O and no SDK imports.
2. **No abstraction without a second implementation** (AP-3). Prefer a plain function.
3. **Docs follow the code once per sprint.** A code card updates only `docs/FLOW.md` (rule 9) and
   the README lines it breaks. Everything else is synced against the code by one docs card per
   sprint (the last card), using the sprint's commits as the list of places to look: `PRD.md`
   (version bump + change log row) → `PRD.ru.md` (same version, translated) → `ARCHITECTURE.md` + new
   ADR if architectural → `../PLAN_30_weeks.md` if the schedule moves. Then run
   `python scripts/check_docs_sync.py`. Exception: a card whose subject is a decision (a new ADR, a
   PRD scope change) writes that decision in its own change.
4. **Untrusted input:** PR content never decides tool calls; tracker writes are drafts only.
5. **Every LLM call goes through the accounting wrapper** and uses a versioned prompt
   file from `prompts/`.
6. **Nothing from Ilyon** in code, eval data, prompts or history. Commits use the personal
   identity configured in this repo.
7. **Secrets** only in `.env` (git-ignored); keep `.env.example` complete.
8. **Code conventions (ADR-0012).** The repo is the owner's portfolio for hiring reviewers, and the
   owner is learning Python: code must read well to a lead and be explainable line by line.
   - Names say what a thing is or does: modules by responsibility, functions start with a verb,
     booleans read as questions (`is_`, `has_`), full nouns for variables (`requirement`, not `req`);
     no abbreviations except `id`, `llm`, `json`, `prd`.
   - Plain English (B1) in names, docstrings and comments; comments explain why.
   - Idiomatic, not clever: comprehensions, `any()`/`all()`, `enumerate`, `join`, f-strings,
     `pathlib` when the line reads as one sentence; no nested comprehensions or tricks.
   - Type hints and a one-line docstring on every public function.
   - `logging` for diagnostics (`config.configure_logging()`), `print` only for real program output.
   - Fail fast on bad config or CLI input; entry points are `main()` under `if __name__ == "__main__":`.
   - `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy` and `uv run lint-imports`
     clean before every commit.
   - When code explained to the owner uses a new idiom, explain it once in the reply.
9. **Keep `docs/FLOW.md` current.** A file in `src/`, `prompts/`, `experiments/` or `scripts/` added,
   removed, renamed or rewired (new caller, new entry point, new storage) → update its diagrams and
   the "State" line in the same change.

## Conventions

Conventional Commits (`feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`); SemVer tag per
milestone (M1 = `v0.1.0`); code, identifiers and comments in English; chat with the owner in Russian.
