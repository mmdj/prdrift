# ADR-0001 — Record architecture decisions; PRD in English with a synced Russian copy

**Date:** 2026-09-24 · **Status:** accepted

## Context

The project runs for 30+ weeks and is built with AI assistants across many sessions. Decisions
made in chat or in study files get lost or contradict each other (example: ADR-0003, accepted on
2026-09-20, was not reflected in `PLAN_30_weeks.md` for four days). The owner reads English slowly,
while the public repository and interviews need English.

## Decision

1. Product requirements live in `docs/PRD.md` (English, canonical) and `docs/PRD.ru.md` (Russian
   copy with the same version marker).
2. The target architecture lives in `docs/ARCHITECTURE.md`; every architectural decision gets a
   numbered ADR in `docs/adr/` (Context, Decision, Consequences, Status).
3. An accepted change updates, in one commit: PRD (EN + RU, version bump, change log), ARCHITECTURE
   and an ADR if architectural, and `04_learning/PLAN_30_weeks.md` if the schedule moves.
4. `scripts/check_docs_sync.py` verifies version, ID set and section count of the two PRD files;
   pre-commit hook and CI step from week 11.

## Consequences

- One place to answer "what are we building and why" in interviews and in every new session.
- Extra work per change (two languages). Accepted: the check script keeps it cheap and honest.
- The earlier `Docs/00_DECISION_cost_layer.md` is filed as ADR-0003 without content changes.
