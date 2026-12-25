# ADR-0007 — Platform limits: Google Docs write-back and scopes, AWS account timing

**Date:** 2026-09-24 · **Status:** accepted · **Amends:** ADR-0004 decision 5 · **PRD:** 2.2.0 ·
**Amended:** 2026-11-26, 2026-11-28 (decision 1: revision check on the edit), 2026-12-25 (decisions 3
and 4: new dates and the container service, ADR-0028)

## Context

A pre-mortem on 2026-09-24 checked platform facts that the PRD 2.0 design depended on.

- **Google Drive API docs:** "Google Workspace editor apps (such as Docs, Sheets, and Slides) don't
  render comments created with the Drive API anchored to content; they treat these comments as
  unanchored comments." The Docs API has no comment endpoints and cannot create suggestions.
  ADR-0004 decision 5 ("Google Docs via comments with proposed text on the passage") is therefore
  not implementable as written.
- **Google OAuth:** the full `drive` scope is a restricted scope (app verification required for
  external users); in "Testing" publishing status, refresh tokens expire after 7 days, which breaks
  a long-running demo.
- **AWS Free Tier since 15.07.2025:** new accounts get up to $200 in credits and a 6-month free
  plan; when either runs out the account closes automatically (90 days to upgrade before data is
  deleted). NAT Gateway and always-on RDS consume credits quickly.

## Decision

1. **Google Docs write-back** = a visible direct edit via the Docs API, executed only after the PM
   approves the exact change in the dashboard; the edited range is highlighted and labelled
   "AI edit, approved by <PM>"; revert is possible from version history. Fallback: a document-level
   comment quoting the passage with a heading link. docx tracked changes remain the full write-back
   path. **Amendment 2026-11-26, corrected 2026-11-28:** the decision keeps a hash of the passage
   the PM saw, not a revision id: Google guarantees a returned revision id for 24 hours only and
   for the user who read it, and a PM may decide days later. Right before the edit PRDrift reads
   the document again with the PM's token. The passage unchanged → the edit is sent with
   `writeControl.requiredRevisionId` set to that fresh revision, so a change between the read and
   the write makes the Docs API reject the whole batch. The passage changed, or the batch is
   rejected → no automatic retry (a retry would apply the edit to text the PM never saw), but a new
   clarification request that shows the changed passage and asks again.
2. **Google access** uses the `drive.file` scope with Google Picker (the user selects each file), not
   the restricted `drive` scope. The OAuth app is published (not left in Testing) before any demo.
3. A **Google platform spike on day 1 of week 16** verifies these facts in code before the rest of
   the Google work starts. **Amendment 2026-12-25 (ADR-0028):** the Google work moved to M7; the spike
   is still its first step.
4. The **AWS account is created at week 20**, not earlier, so the 6-month free plan covers weeks
   20–30 and the start of the job search; a budget alarm is set on day one; no NAT Gateway; resources
   are stopped when idle; before month 6 the owner decides between upgrading and tearing down.
   **Amendment 2026-12-25 (ADR-0028):** the account is created in the middle of January 2027, when the
   cloud work starts (M6), so the free plan ends in the middle of July 2027 or when its credits run out.
   The container service is Amazon ECS Express Mode on Fargate: AWS App Runner, named in the first
   plan, is closed to new customers since 30.04.2026.

## Consequences

- Google Docs write-back is less elegant than Word tracked changes but honest and approved.
- A document edited by someone between the decision and the write gets no blind edit; the PM
  answers once more instead (amendment 2026-11-26). A decision taken days after the read still
  works, because no stale revision id is sent (correction 2026-11-28).
- Using `drive.file` means the product sees only files explicitly picked — also a privacy selling
  point.
- The demo's hosting after the free plan is an explicit decision, not a surprise account closure.

## Sources

developers.google.com/workspace/drive/api/guides/manage-comments;
developers.google.com/workspace/docs/api/reference/rest/v1/documents/batchUpdate (`WriteControl`);
developers.google.com/workspace/docs/api/reference/rest/v1/documents (`revisionId`: valid 24 hours, one user); aws.amazon.com "AWS Free Tier now
offers $200 in credits and 6-month free plan" (July 2025).
