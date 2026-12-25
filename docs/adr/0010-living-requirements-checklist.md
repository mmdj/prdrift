# ADR-0010 — Living requirements checklist

**Date:** 2026-09-25 · **Status:** accepted · **PRD:** 2.5.0 (F-45, G-9, US-10) ·
**Amended:** 2026-11-30 (decision 4: the PR comment carries the checklist itself, not a link),
2026-12-25 (decision 4: the dashboard view is Later, ADR-0028)

## Context

The competitor check of 2026-09-25 found PRDone, whose pitch is: turn a dense product document
into a readable, annotated checklist of requirements, kept honest against the real build by the
team and their AI agent. The owner accepted this as a PRDrift feature.

Most of the data already exists: the approved requirement set (F-03, F-04), per-run statuses with
evidence (F-08, F-09), decisions (F-22). What was missing is a **human- and agent-facing view** of
it, and a way to record manual "done" claims without trusting them blindly — the exact weakness of
classic traceability tools, where a human ticks a box and nobody reads the code.

## Decision

1. The checklist is a **generated view**, never a source of truth: `domain/checklist.py` builds it
   from the approved requirement set, the latest statuses, decisions and manual ticks. It is
   rebuilt after every run and every decision. Pure domain code, no I/O.
2. Each item: `REQ-ID`, plain-language line, verbatim quote + link to the original anchor,
   `critical` / `ambiguous` flags, phase, current status with evidence (PR, file, lines), open
   clarification requests and decisions.
3. **Manual ticks are claims.** They are stored in a new INSERT-only table `checklist_ticks` (who,
   when, note). A tick without code evidence is shown as "claimed, unverified"; a later run that
   finds `CONTRADICTED` or `MISSING` flags the tick. Ticks never change requirement statuses.
4. Delivery, reusing existing channels only:
   - M3 (moved from M2): Markdown via `domain/checklist_markdown.py`, printed by
     `prdrift checklist {document}` and shown inside the PR comment. Nothing is committed to the
     client repository (NG-5).
     *Delivery choice, 2026-11-30 (DRIFT-42):* the PR comment carries the checklist as a collapsed
     `<details>` section of the existing comment, not as a link: PRDrift has no public page yet to
     link to, and a file in the client repository is ruled out by NG-5. The section shows every
     PR of the document (a PR not merged yet is marked "not merged", ADR-0016), so it is left out
     of the result fingerprint (ADR-0020): a change made only by another PR updates the comment in
     place instead of moving it. It is the first part cut when the comment is over GitHub's limit,
     replaced by a line that names `prdrift checklist {document}`. The renderer moved from
     `adapters/export/` to `domain/`, because the comment, which is domain code, renders it too.
   - M4: a view in the Streamlit demo.
   - M5: MCP tool `get_requirements_checklist` on the existing MCP server (F-37), so AI coding
     agents read the approved requirements before writing code. Read-only.
   - Later (was M8 until ADR-0028): dashboard view with manual ticks.
5. No new container and no new external write path.

## Consequences

- Portfolio: a visible, easy-to-demo artifact from week 5–6, before the dashboard exists.
- Positioning: "every tick is backed by code evidence" is the direct answer to document-level
  traceability tools (Jama, Polarion) and to checklist tools that trust the author.
- One more data table and one MCP tool; the domain function is small and testable without an LLM.
- Risk: agents that read the checklist may copy requirement text into code comments — harmless,
  but quotes in the checklist must stay short to limit token cost for the agent.
