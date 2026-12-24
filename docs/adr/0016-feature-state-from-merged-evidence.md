# ADR-0016 — Feature state comes from evidence of merged PRs

**Date:** 2026-11-08 · **Status:** accepted · **PRD:** 2.11.0 (F-08, F-12, OQ-9, OQ-15) · **Related:**
ADR-0003 (raw input is not persisted), ADR-0014 (stable requirement identity), ADR-0015

## Context

A feature usually arrives in several PRs under one source PRD. The architecture said "feature
coverage = latest status per requirement". Walking through a feature shipped in two PRs showed three
holes:

1. PR 2 does not touch a requirement finished in PR 1, gets `NOT_IN_THIS_PR`, and that status
   overwrites `DONE`.
2. A `DONE` from an open or abandoned PR looks the same as a `DONE` from merged code.
3. A status keeps only a quote, so PR 2 cannot tell whether it changed the code behind a `DONE`.

## Decision

- PRs are never linked to each other. Each PR links to a document; statuses hang on the document's
  requirements. "What was done before" is a query by repository and document.
- Feature state of a requirement = its latest `DONE` or `CONTRADICTED` from a **merged** PR, ordered
  by merge time. No other status changes it.
- **Inside one PR only its newest run counts** (owner, 2026-12-23, DRIFT-97): if push 1 gave `DONE` and
  push 2 of the same PR removed the code and gave `MISSING`, the PR says `MISSING`. PRs are compared
  after that, so a later PR that does not touch the feature still does not hide a `DONE` of another PR.
  "Newest run" is taken per requirement: the newest run of the PR that judged it. A PR is the
  repository and the number together, because two repositories may check one document. The checklist
  (F-45) uses this rule today, in `domain/checklist.py` and in the SQL query, for open PRs too.
- A merged PR is recorded in `pull_request_merges` from the `closed` delivery with `merged: true`.
  That delivery starts no paid check.
- A `DONE` keeps evidence: file, symbol, verbatim quote, head sha. Line numbers are for links only,
  because they go stale. The sha is for audit: after a squash merge that commit is not on the base
  branch.
- In a later PR, per recorded `DONE`: evidence file or symbol untouched by the diff → the state stays,
  no model call (F-11). Symbol changed, or the quote is gone from the file at the PR head → re-check
  that one requirement against the current code.

## Consequences

- Statuses stay INSERT only; state is computed, no mutable "current status" column.
- `DONE` means "confirmed in that PR, its evidence not changed since", not "true today". A change in a
  helper the evidence calls is not noticed without a call graph. The feature-completion check before
  release (OQ-9) is what re-checks everything against the full code.
- Evidence stores short code quotes. How long client code text may be kept is OQ-11.
- `RequirementStatus` in code has only `diff_quote` today, and the run keeps the head sha. File and
  symbol come with a check prompt that returns them (`db_schema_draft.md` §2.9).
