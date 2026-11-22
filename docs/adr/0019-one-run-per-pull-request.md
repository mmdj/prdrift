# ADR-0019 — One run per pull request at a time: a session-level advisory lock

**Date:** 2026-11-22 · **Status:** accepted · **PRD:** 2.14.0 (AP-7, F-14) ·
**Related:** ADR-0003 (cost layer), `docs/db_schema_draft.md` §2.13

## Context

Webhook checks run in worker threads after the 202 answer. Two deliveries of one PR (a push and
`/drift check` a few seconds apart) ran at the same time with nothing between them:

1. both missed the exact check cache and both paid the model, which breaks AP-7 "billed once";
2. on the first check both found no PRDrift comment and both created one, which breaks F-14
   "one comment";
3. an older head that finished last overwrote the comment of a newer head;
4. with file storage on Windows, the second run could fail while the first one wrote the same PRD
   copy.

Delivery dedupe does not help: these are two different deliveries. The cache does not help
either: it is written only after the paid call.

Two ways to serialize the runs of one PR in PostgreSQL were weighed:

- a **session-level advisory lock** on a connection of its own. It is simple, needs no table and
  keeps no transaction open during the LLM call. A crashed process closes its connection, and
  PostgreSQL frees the lock. But a process that hangs keeps the lock;
- a **claim row** in a small `pull_request_locks` table with an expiry. It also frees a PR whose
  worker hangs, and it needs no connection held for the whole run. It is more code, and the
  expiry must be longer than the longest run.

Today there is one server process, and every GitHub and LLM call already has a timeout, so a run
cannot hang forever.

## Decision

1. **A port, `PullRequestLock`** (`application/pull_request_lock.py`): `hold(key)` is a context
   manager that waits until no other run holds the PR, holds it during the block and releases it
   also on an error. The key is `(tenant_id, repository_id, pull_request_number)`; the repository
   id is GitHub's own, which survives a rename. Two adapters
   (`adapters/storage/pull_request_locks.py`): a `threading.Lock` per PR for the file storage, and
   the advisory lock for Postgres. `PRDRIFT_STORAGE` picks one, built once per process.
2. **The Postgres adapter** takes its own connection, not a Session of the stores, from an engine
   of its own **without a pool** (`NullPool`, `storage/factory.py get_lock_engine()`). A run holds
   that connection for minutes: taken from the stores' pool (5 + 10), 15 parallel runs would take
   every connection, and the stores of the runs holding a lock could not get one (they fail after
   the 30 s pool wait). Without a pool the connection is really closed at the end, so a lock can
   never go back into a pool either. One short transaction tries `pg_try_advisory_lock(id)`; if
   the PR is busy, it logs that the run waits, sets `SET LOCAL lock_timeout` (30 minutes) and
   calls `pg_advisory_lock(id)`. The commit ends the transaction and the limit, and the lock stays
   with the connection. `pg_advisory_unlock(id)` runs in `finally`; if it fails (most often the
   database dropped the connection, and its lock with it), the connection is invalidated and the
   run goes on. The id is the first 8 bytes of a sha256 of the key: the same number in every
   process (Python's `hash()` is not).
3. **The second run waits** (blocking `pg_advisory_lock`, not `pg_try_advisory_lock`). After the
   wait it takes the first run's cache entry (0 LLM calls) and updates the same comment, or it
   checks the newer head. Skipping instead would leave a PR with the result of an old head.
4. **The lock covers the whole run, publishing included.** Before publishing, the run reads the PR
   head again (`DiffSource.get_pull_request_head_sha()`); if it moved during the check, the run
   publishes nothing and logs it: the delivery of the new head is waiting for the lock.
5. **Timeouts bound the lock:** GitHub requests 30 s, LLM calls the provider timeout with one
   retry, the database connect 5 s. A wait over 30 minutes fails the run with an ERROR log, and
   nothing is published.

## Consequences

- One PR is billed once per head and has one comment, also with several server processes on one
  database. Runs of different PRs do not wait for each other.
- Each run that holds or waits for a lock opens one more database connection for its whole
  time, outside the stores' pool. PostgreSQL allows 100 connections by default: enough for one
  server; a queue with many workers counts them again.
- Different PRs do not wait for each other, also when they link one PRD. Their runs may both
  extract the same new PRD version (paid twice), and with **file storage** on Windows one of them
  can still fail while the other replaces a snapshot file (`data/snapshots/`). The PRD copy, a
  file in both storages, is created once and never replaced (`write_text_once()`), so the
  Postgres storage is not affected. A lock per document comes with the queue if this shows up.
- One more GitHub request per published comment (the PR JSON).
- **Revisit with the job queue and several workers:** replace the Postgres adapter with a claim
  row with an expiry. A hung worker then frees its PR after the expiry, and PgBouncer in
  transaction pooling mode, which breaks session-level locks (the next statement may run on
  another server connection), can sit in front of the database. The port stays; no core code
  changes.
- A server setting `idle_session_timeout` would close the holding connection during a long LLM
  call. It is off by default; it must stay off for the PRDrift database role.
