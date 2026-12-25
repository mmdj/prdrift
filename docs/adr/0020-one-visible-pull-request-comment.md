# ADR-0020 — One visible PR comment: stored by id, a changed result moves to the bottom

**Date:** 2026-11-22 · **Status:** accepted · **PRD:** 2.15.0 (F-14) ·
**Related:** ADR-0019 (one run per PR), `docs/db_schema_draft.md` §2.14 ·
**Amended by:** ADR-0010 (2026-11-30: the checklist section is left out of the result fingerprint),
ADR-0028 (2026-12-25: the merge gate, OQ-14, is decided at M7, not M5)

## Context

F-14 said "one comment per PR, updated in place". Two problems came out of it:

1. **The comment was found by search.** Every run read the PR conversation page by page and
   looked for our marker, at most 3000 comments. If PRDrift first commented on a PR that already
   had more than 3000 comments, the search never reached ours, and every later run created a new
   comment. Every run of a large PR also read up to 30 pages (review, 2026-11-12).
2. **The newest result stayed far up.** The comment was updated where it was first created. On a
   busy PR the newest check sat far above the latest discussion, and nobody noticed that it
   changed (live check on the sandbox PR, 2026-11-22).

Three ways to keep the newest result visible were weighed:

- **delete the old comment and post a new one:** the history of earlier results is lost;
- **post a new comment on every run:** the conversation fills with copies, and every run notifies
  every watcher, also when nothing changed;
- **minimize the old comment as outdated and post a new one only when the result changed:** the
  history stays readable on a click, an unchanged result notifies nobody.

## Decision

1. **Store our comment per PR** (`pull_request_comments`, revision `0004`; a JSON file per PR in
   the file storage): the REST id, the GraphQL `node_id` and the result fingerprint. The
   `PullRequestCommentStore` port lives in `application/publisher.py`, next to `Publisher`. The
   row is read and written under the per-PR lock of ADR-0019, so two runs never start from the
   same stored comment.
2. **The result fingerprint** is the sha256 of the comment body without the parts that change on
   every run: the run id and the cost (`make_result_fingerprint()`,
   `domain/pull_request_comment.py`). A new head commit, status, decision message or waiting list
   changes it; a cache hit on the same head does not. A comment over the length limit is cut at a
   point counted without the run id and the cost, so a cache hit with shorter cost words
   ("cost $0.0000" instead of "cost n/a (free provider)") cuts it at the same place.
3. **The application computes the fingerprint and passes it with the stored comment; the adapter
   decides** (`GitHubClient.publish_pull_request_comment()`):
   - same fingerprint → `PATCH` the stored comment by id: no list is read, an edit notifies nobody;
   - changed fingerprint → GraphQL `minimizeComment` with the classifier `OUTDATED`, then `POST` a
     new comment; the run stores the new id and fingerprint;
   - the minimize fails (no permission, a GraphQL `errors` list, which GitHub sends with HTTP 200)
     → `PATCH` in place and log a WARNING: never two visible PRDrift comments. A deleted comment
     cannot be minimized either: then the `PATCH` answers 404 and the search below runs, with no
     WARNING.
4. **The search is only a fallback:** no stored comment (a PR commented before this change) or the
   stored id answers 404 (someone deleted it). It takes the **newest** own comment with the
   marker, because the earlier ones are minimized, and computes that comment's fingerprint from
   its body. If the search reads 3000 comments without finding the marker, nothing is published
   and the run logs an ERROR: a new comment there would repeat on every run.
5. **Checked on GitHub (2026-11-22, `mmdj/prdrift-sandbox#1`):** the owner's fine-grained token
   may minimize a comment through `POST /graphql` (`isMinimized: true`, reason `outdated`); a
   second minimize of the same comment also succeeds; an unknown id answers HTTP 200 with an
   `errors` list (`NOT_FOUND`).

## Consequences

- A PR with any number of comments keeps one visible PRDrift comment; a normal run makes one
  GitHub write and reads no comment list.
- A changed result notifies the PR's watchers once, because it is a new comment. An unchanged
  result notifies nobody.
- The first run on a PR commented before this change searches once, then stores the id.
- A PR with more than 3000 comments and no stored comment never gets a first PRDrift comment:
  the run logs an ERROR instead.
- A lost database write after a changed result leaves the stored row on the minimized comment.
  The next changed result minimizes that one again and leaves the comment of the lost write
  visible beside the new one: a rare second comment, only after a failed write.
- If the minimize succeeds and the `POST` then fails, no PRDrift comment is visible until the next
  run, which minimizes the same comment again (that succeeds) and posts the new one.
- A commit status next to the merge button is not part of this decision: it belongs to OQ-14
  (merge gate, M5) and OQ-16 (where the report lives).
