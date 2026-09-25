# PRDrift — rules for AI assistants

Formerly "Drift Detector" (renamed 2026-09-25, ADR-0009).

Read before writing code or docs in this repository.

## Sources of truth

- `docs/PRD.md` — what and why (canonical, English). `docs/PRD.ru.md` — synced Russian copy.
- `docs/ARCHITECTURE.md` — target architecture and where each piece of code lives.
- `docs/adr/` — accepted decisions. ADR-0003 (cost layer) overrides older proposals in `docs/adr/sources/`.
- Schedule: `../PLAN_30_weeks.md`; current week: `../../progress_log.md`.

## Hard rules

1. **Follow ARCHITECTURE.md.** New code goes to the location given in §4/§10 for the current
   milestone. Respect the dependency rule: `domain` has no I/O and no SDK imports.
2. **No abstraction without a second implementation** (AP-3). Prefer a plain function.
3. **Any accepted change → update the docs in the same change:** `PRD.md` (version bump + change
   log row) → `PRD.ru.md` (same version, translated) → `ARCHITECTURE.md` + new ADR if architectural →
   `../PLAN_30_weeks.md` if the schedule moves. Then run `python scripts/check_docs_sync.py`.
4. **Untrusted input:** PR content never decides tool calls; tracker writes are drafts only.
5. **Every LLM call goes through the accounting wrapper** (from week 4) and uses a versioned prompt
   file from `prompts/`.
6. **Nothing from Ilyon** in code, eval data, prompts or history. Commits use the personal
   identity configured in this repo.
7. **Secrets** only in `.env` (git-ignored); keep `.env.example` complete.
8. The owner is learning Python: code must be explainable line by line; no clever one-liners, short
   English comments, type hints.

## Conventions

Conventional Commits (`feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`); SemVer tag per
milestone (M1 = `v0.1.0`); code, identifiers and comments in English; chat with the owner in Russian.
