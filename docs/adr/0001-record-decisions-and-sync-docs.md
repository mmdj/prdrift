# ADR-0001 — Record architecture decisions; PRD in English with a synced Russian copy

**Date:** 2026-09-24 · **Status:** accepted

## Context

The project is built with AI assistants across many sessions. Decisions made in a conversation get
lost or contradict each other. The repository is in English, and the requirements are also discussed
in Russian, so the PRD is needed in both languages.

## Decision

1. Product requirements live in `docs/PRD.md` (English, canonical) and `docs/PRD.ru.md` (Russian
   copy with the same version marker).
2. The target architecture lives in `docs/ARCHITECTURE.md`; every architectural decision gets a
   numbered ADR in `docs/adr/` (Context, Decision, Consequences, Status).
3. An accepted change updates, in one commit: PRD (EN + RU, version bump, change log), ARCHITECTURE
   and an ADR if architectural.
4. `scripts/check_docs_sync.py` verifies version, ID set and section count of the two PRD files;
   it runs in CI, and a pre-commit hook is planned.

## Consequences

- One place to answer "what are we building and why" for every reader and in every new session.
- Extra work per change (two languages). Accepted: the check script keeps it cheap and honest.
- The earlier decision on the cost layer is filed as ADR-0003.
