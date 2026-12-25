# ADR-0024 — Only a person sets `NOT_IN_THIS_PR`; whatever the check does not find is `MISSING`

**Date:** 2026-12-08 · **Status:** accepted · **PRD:** 2.20.0 (F-08, F-11, flow B, OQ-9) ·
**Related:** ADR-0016 (feature state from merged evidence), ADR-0015 (`NOT_VERIFIED`),
ADR-0022 (embedding model), OQ-14 (merge gate), OQ-15 (phases of one feature) ·
**Amended by:** ADR-0028 (2026-12-25: phases of one feature, OQ-15, are decided at M7, not M5)

## Context

OQ-9 (option C+) let the model answer `NOT_IN_THIS_PR` when the diff does not touch the area of a
requirement, and F-11 planned the same status for requirements that the structural skip sends to
no model at all. Both are guesses about the PR's scope made by a machine:

1. On the first self-check of a Jira-card PR, the unimplemented parts of the card got
   `NOT_IN_THIS_PR`. For a card the card is the PR's scope, so those parts were simply not done.
2. With retrieval (F-10), a requirement whose implementing code was not retrieved looks to the
   model exactly like a requirement nobody implemented. If the model may answer `NOT_IN_THIS_PR`,
   a real gap can be hidden behind a "not my PR" answer, and no one is asked.
3. Which requirements a PR is meant to cover is a planning decision. It belongs to the product
   manager, who knows the plan; the diff does not.

## Decision (owner)

1. `NOT_IN_THIS_PR` is a decision of a person for one PR (the product manager, later also the
   lead). Neither the model nor PRDrift's code ever sets it. Until the PR command or the review
   page for it exists, nobody sets it.
2. Every requirement the check does not find implemented in the PR is `MISSING`. The `reason`
   says which case it is: "the PR changes related code but does not implement it" or "no code of
   this PR relates to it". This is a reason, not a new status.
3. The structural skip (F-11) still saves the LLM call. A skipped requirement gets `MISSING` with
   the reason "no code of this PR relates to it" and the skip's threshold.
4. A `MISSING` from this PR does not change the feature state (ADR-0016, unchanged). A requirement
   already `DONE` in a merged PR is shown as done (with that PR) and is not listed as needing
   attention.
5. A model answer `NOT_IN_THIS_PR` (from an older prompt version) is turned into `MISSING` by the
   status gate, with a reason prefix that says so. New prompt versions do not offer the status.
6. `NOT_VERIFIED` (ADR-0015) and `NEEDS_DECISION` stay: they are set by facts (files not read, a
   failed quote check, an ambiguous requirement), not by a guess about scope.

## Consequences

- Honest by default: a gap is never hidden by the machine. The cost is more `MISSING` on a PR of
  a large PRD shared by many PRs. Until the PM command exists, the PR comment keeps `MISSING` in
  its own neutral section (OQ-9), and the "no code of this PR relates to it" items will be counted and
  folded there (planned, DRIFT-76).
- A retrieval miss now always becomes a false `MISSING`, so the recall threshold of the DRIFT-49
  gate is measured with this rule and is expected to be higher.
- Phases of one feature (OQ-15) and the PM command for `NOT_IN_THIS_PR` become the main noise
  control; both are M5 work (DRIFT-33).
- The merge gate (OQ-14) must not block on "no code of this PR relates to it" items by default.
- Eval case5 (a PR about something else) is relabelled from `NOT_IN_THIS_PR` to `MISSING`; older
  eval results are not comparable on that case.
- The database keeps `NOT_IN_THIS_PR` as an allowed value (a person's decision); no migration.
- Old data: exact-cache entries saved before this decision can hold the model's `NOT_IN_THIS_PR`
  under the same key, so the rule is applied again on every cache hit. The run history is
  insert-only: statuses `NOT_IN_THIS_PR` that the model wrote before this decision stay in it, and
  the checklist can show one until the next check of that PR. They are not rewritten.
