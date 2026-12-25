# ADR-0026 — Tracker order: Jira first in M5, Asana later

**Date:** 2026-12-21 · **Status:** accepted; the order of trackers stands, its milestone moved from M5 to
M7 (ADR-0028, 2026-12-25): read "M5" below as "M7" · **PRD:** 2.21.0 (F-19, F-35, OQ-12) ·
**Amends:** ADR-0021 (scope: what replaces the one-card stopgap and when) ·
**Related:** ADR-0002 (ports only with a second implementation)

## Context

The plan put Asana first (F-19, M5) and the full Jira adapter last (F-35, M7). ADR-0021 then moved
one narrow Jira use forward: reading the "Done when" section of one card, read only. It said the
`Tracker` port comes with the second tracker, Asana, and that the stopgap is replaced at M7.

The product review of 2026-12-13 changed the order (owner):

- Reading one Jira card is already built, and the project's own cards (`DRIFT`) are a live test bed
  for comments, subtasks and conflicts. Asana has no such test bed here.
- The audience hypothesis is regulated medtech (PRD §2); such teams, and the fintech and corporate
  employers the portfolio targets, mostly use Jira.
- The guiding principle of the review is to pass every milestone with the smallest slice. One
  tracker done end to end beats two half done.

## Decision

- **Jira is the tracker of M5.** The core of F-35 moves from M7 to M5: read a task, its subtasks and
  comments (Hebrew included), write comments and subtasks, through the Jira API or a Jira MCP server.
  What M5 does not cover (more write kinds, edge cases found on real use) stays in M7.
- **Asana (F-19) moves to Later.** No Asana adapter and no Asana MCP in M5.
- **The ADR-0021 stopgap is replaced in M5, not in M7.** The M5 adapter reads free task text and
  comments; the "Done when" reader becomes one of its modes. The read-only rule of ADR-0021 holds
  until the M5 writes, which stay drafts and comments marked as AI (NFR-5).
- **Login in M5 stays the API token from the server's environment** (ADR-0021), now with the write
  scope as well (`read:jira-work` and `write:jira-work`), because M5 posts comments and subtasks. The
  account should still see only the checked projects. OAuth for Jira comes in week 16 with the
  Google OAuth work, so each customer grants access to its own site.
- **No `Tracker` port in M5** (AP-3): Jira is still the only tracker, so the plain `TrackerTask`
  type and reader functions passed in by the entry point stay. The port comes with the second
  tracker, whichever it is (GitHub Issues, Asana, or Confluence-adjacent work if discovery asks).
- OQ-12 keeps the Confluence question open: if discovery buyers keep PRDs in Confluence, the
  Confluence source moves up to M7.

## Consequences

- Week 13 builds `adapters/trackers/jira.py` beyond one card instead of `asana.py`; week 15 uses a
  Jira MCP server instead of the Asana MCP; OAuth for Jira comes with the Google work, Asana OAuth
  is not built.
- M7 keeps only the rest of F-35, so week 23 has room for the GitHub App.
- The conflict, clarification and decision-log features (F-20 – F-22) are tested on real `DRIFT`
  cards from the start.
- A team on Asana is not served by the prototype; that is accepted for the portfolio stage.
