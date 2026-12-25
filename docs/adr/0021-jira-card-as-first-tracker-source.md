# ADR-0021 — Jira is the first tracker PRDrift reads task text from: one card, read only

**Date:** 2026-11-28 · **Status:** accepted, scope amended by ADR-0026 (Jira is the first full tracker) and ADR-0028 (the stopgap is replaced in M7) · **PRD:** 2.17.0 (F-05, F-06, F-35, R-17) ·
**Related:** ADR-0017 (registered documents), ADR-0018 (per-requirement decisions),
ADR-0014 (requirement identity by `quote_key`)

## Context

The plan reads tasks from a tracker late: Asana with comments at M5 (F-19), Jira at M7 (F-35).
Until then PRDrift checked its own pull requests against a scratch file that the owner wrote by
hand and registered as the document `current-task`. That is a step nobody does in a real team,
and it is easy to forget: the PR is then checked against the previous task.

Owner decision 2026-11-25: test PRDrift in real conditions as early as possible. Our own tasks
already live in Jira (project `DRIFT`), and every card is written to one template whose "Done
when" section holds code behaviour only. So the card itself can be the source of the
requirements, with no scratch file.

## Options

- Keep the scratch file until M5: no new integration, but every self-check stays artificial.
- Build the full Jira adapter now (F-35): comments, subtasks, writes, free task text. Weeks of
  work that belong to the tracker phase, and the comment and conflict logic (F-19 – F-22) is not
  designed yet.
- Read one field of one card now: the "Done when" section, read only. A few days of work; the
  rest stays where it is planned.

## Decision

- **Jira Cloud is the first tracker PRDrift reads**, moved up from M7 for this one use.
  `prdrift ingest --jira DRIFT-N`, a PR event and `/drift check` read the card with
  `GET /rest/api/3/issue/{key}?fields=summary,description` (httpx, 20 s timeout, no SDK).
- **Read only.** PRDrift never writes to Jira: no comments, no transitions, no fields. The token
  is used for this one GET.
- **The token.** Basic auth with an account email and an API token from the server's environment
  (`PRDRIFT_JIRA_BASE_URL`, `PRDRIFT_JIRA_EMAIL`, `PRDRIFT_JIRA_API_TOKEN`), never from
  `.prdrift.yml`. A classic API token acts with every right of its account, so the account should
  see only the projects PRDrift checks; a token with scopes should get only the read scope for
  Jira work (`read:jira-work`). The token stays inside the HTTP client: it is not stored on an
  object, logged or put into an error line.
- **Only the "Done when" section becomes the document** (up to the next heading of the same
  level); "Process" and "Implementation notes" never reach the extraction. The ADF description is
  turned into Markdown by a pure function in `domain/task_text.py`. A card without the section
  fails with one line and no LLM call, on purpose: this path is for cards written to our template.
- **The card is a registered document** named `jira:DRIFT-N` (ADR-0017): snapshot, extraction
  flagged "AI-extracted from task text" (F-05), one decision per requirement (ADR-0018). A changed
  card is a new version, and the decisions are carried over by `quote_key` (ADR-0014).
- **A branch links a PR to its card only for the configured project.** `.prdrift.yml` of the base
  branch names it (`jira: {project: DRIFT}`); a branch that starts with `DRIFT-N` or `DRIFT-N-{slug}`
  then links card `DRIFT-N`. Any other key is ignored. With a key, the PR is checked against the
  card only; the `documents` entries (such as `current-task`) stay the fallback for a branch
  without a key. The comment names the entries whose paths the PR touches as not checked, because
  the branch name is written by the PR author and must not switch a PRD check off unseen.
  `/drift approve jira:DRIFT-N` works only on the PR whose branch links that card, and no other
  document may be registered under a `jira:` name.
- **No `Tracker` port yet** (AP-3): Jira is the only tracker, so the application layer uses a
  plain `TrackerTask` type and a reader function passed in by the entry point. The port comes with
  the second tracker (Asana, F-19).

### Why the branch key needs the configured project

The branch name is written by the PR author (R-17). If any key in a branch counted:

- a PR could name a card of another project that the PRDrift account can see, and the PR comment
  would print that card's requirements into a repository whose readers have no access to it;
- names that only look like keys would call Jira by accident (`UTF-8-fix`, `HOTFIX-2-login`);
- a PR could be pointed at a card with weaker requirements than its own task.

The project in the base-branch config limits the first two to cards of the repository's own
project and makes the call happen only where a team asked for it. The third gap stays as R-17
describes it: the comment names the card and its version, so a reviewer sees a wrong link.

### Stopgap scope

This is a stopgap for our own standardized cards. It reads no comments, no subtasks, no linked
documents and no free-form description. Reading a client's free task text (F-05), comments with
requirement changes, conflicts between them, clarification requests to the PM and the decision
log (F-19 – F-22, M5), and the full Jira adapter (F-35, M7) stay where the plan puts them. When
they are built, this path is replaced, not extended.

## Consequences

- PRDrift checks its own PRs against the real task: a branch `DRIFT-N-{slug}` is enough, and the
  scratch file `current-task` is needed only for work without a card.
- Every check of a linked PR makes one Jira request before any LLM call; an unchanged card is the
  same version and costs no extraction. A registered copy cannot go stale here (R-18), because the
  card is read on every run.
- A server with `jira:` in a repository's config but no Jira login, a card that is not found and a
  card without "Done when" each give one problem comment and no LLM call. A rejected login, a
  timeout or Jira being down is the server's problem, like GitHub being down: an ERROR log, a
  `failed` run, the last comment kept, and the delivery can be sent again. Only a
  `/drift approve` or `/drift reject` stored in that run gets an answer: the decision counts, and
  the check did not run.
- The card text goes to the LLM provider, like a PRD does; the same data rules apply (NFR-7).
- Database revision `0007` adds the source kind `jira`.
- A PR without a key in its branch (free-text links, other trackers) is still not linked to a
  task; how that works is decided with the tracker phase.
