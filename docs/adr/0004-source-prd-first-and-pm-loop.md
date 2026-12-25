# ADR-0004 — Source PRD as the main input, canonical snapshot, product-manager decision loop

**Date:** 2026-09-24 · **Status:** accepted · **PRD:** 2.0.0 · **Amended by:** ADR-0007 (decision 5,
Google Docs write-back), ADR-0026 (decision 6: Jira first), ADR-0028 (decision 7: phases group features,
they no longer set the order of work)

## Context

PRD 1.0.0 assumed a task with explicit acceptance criteria as the main input. The owner, from real
practice: explicit criteria almost never exist; requirements live in Word documents and Google Docs
with comment threads, and decisions are made in tracker comments, often in Hebrew. The owner wants
the product to check the PRs of a large feature against its source PRD, to ask the product manager
when sources disagree, and to act on the answers. PDF sources are excluded; Confluence/Notion,
auditor export and mutation testing at scale are out of the prototype.

## Decision

1. **Main input = source PRD** (docx, Google Docs); small tasks without a PRD fall back to
   requirement extraction from task text.
2. **Canonical Markdown snapshot, one-way sync** (owner's proposal): the original is converted once
   per revision into Markdown with anchors back to the original and its comments; all analysis
   reads the snapshot and the extracted requirement list; the original is re-read only when its
   hash or revision changes. Writes go to the original only; the snapshot is regenerated.
3. **Requirements are extracted once per snapshot and approved by a human** before any PR is
   checked against them. IDs stay stable across versions by matching requirements by meaning; the
   PM confirms the matches.
4. **Humans decide disputed truth** (AP-11): conflicts between PRD, tracker comments, earlier
   decisions and code become clarification requests with quotes and links; answers are logged and
   executed deterministically (subtask, AI-marked PRD edit, phase deferral, wait).
5. **Write-back is never silent:** docx via tracked changes authored "Drift Detector (AI)"; Google
   Docs via comments with proposed text (the Docs API cannot create suggestions — to be verified at
   week 20).
6. **Asana first** (owner knows it; official API and MCP; realistic "no formal criteria" data),
   **Jira second** (week 23), both behind the `Tracker` port.
7. **Phasing:** phase 1 (core) before the week-11 gate; phase 2 (PM loop) weeks 13–17; phase 3
   (product) weeks 16–29. Nothing from phases 2–3 enters weeks 10–11.

## Consequences

- Stronger positioning for the regulated buyer (evidence + PM loop); the portfolio story gains
  human-in-the-loop design, a LangGraph use that is more than a loop, and document engineering.
- New risks: extraction errors (mitigated by approval + extraction evals), ID stability across
  versions, Hebrew retrieval, Google API limits; recorded in PRD §13.
- Eval work grows by one level (extraction), paid for by the generator that already knows the
  planted requirements.
- Week load increases from week 13; phase-3 overflow goes to the week-30 buffer.
