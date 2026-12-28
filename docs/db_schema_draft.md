# Database schema draft — M2

**Status:** built for M2 (see the dated notes); draft on paper 2026-11-11. 2026-11-15: §2.1–§2.6 built as code
(`src/prdrift/adapters/storage/postgres.py`, Alembic revision `alembic/versions/0001_*.py`); §2.7–§2.14
still on paper. 2026-11-22: §2.10–§2.12 built (revision `0003`, read and written in
`adapters/storage/postgres_records.py`); `webhook_deliveries.repository_id` stays NULL for now, because
the repository row is written later in the run; the 90-day delete of `check_cache` is not built yet
(its index is). 2026-11-22: §2.14 built with its result fingerprint (revision `0004`, ADR-0020).
2026-11-23: §2.7–§2.9 and §2.16 `pull_request_merges` built (revision `0005`, written in
`adapters/storage/postgres_records.py` `PostgresRunHistory`); the differences from the paper are noted
in each section. 2026-11-24: every table of §2 is built (revisions `0001`–`0005`) and was used by a
live sandbox run; §2.13 is a lock, not a table. 2026-12-03: revision `0006` (status and `updated_at` of
`webhook_deliveries`, §2.11) and `0007` (source kind `jira`, §2.3 and §2.4) are built; the living
checklist and the embedder port added no table and no column. 2026-12-24: revisions `0009`–`0011`,
`0013` and `0014` are built (embedding rows of the ledger §2.10, masked secret counts §2.7,
`NOT_VERIFIED` §2.9, `search_queries` §2.17, `code_selection` §2.8). `0008` and `0012` built
`snapshot_sections`, the PRD sections with their vectors, and `0015` dropped it, because no check read
them (ADR-0023). What is still on paper is §5 (later milestones) and the 90-day delete of
`check_cache`. Target model: [`ARCHITECTURE.md`](ARCHITECTURE.md) §5 (domain) and §7 (data model);
rules: AP-6 (tenant isolation), AP-7 (idempotency), PRD NFR-7 (privacy), NFR-8 (isolation),
F-02 (change detection), F-04 (approval), ADR-0014 (IDs), ADR-0016 (evidence), ADR-0017
(registered documents).

Scope: what M2 needs to replace the files in `data/` and to add `/drift approve`, and what M3 has
added since. Every other table of §7 waits (see "What waits").

---

## 1. Rules that hold for every table

- **`tenant_id` in every table**, `NOT NULL`, first column of every index the code queries by
  (AP-6, NFR-8). Every query of the storage adapter takes `tenant_id` as a required argument.
- **Composite foreign keys with the tenant.** A child points to its parent by `(tenant_id, id)`, not
  by `id` alone. Each parent has `UNIQUE (tenant_id, id)` for that. Then a row of tenant A can never
  point to a row of tenant B, even if code passes a wrong id: the database refuses it
  (isolation by construction, AP-6).
- **A copied parent id is pinned by the same FK.** When a row keeps two paths to one parent (a
  status names its requirement and its run's requirement set; a requirement set names its snapshot
  and that snapshot's document), the copy goes into the composite FK of both paths, so the two can
  never disagree: `(tenant_id, requirement_set_id, requirement_id)` → `requirements`, not
  `(tenant_id, requirement_id)` alone. The parent gets the matching `UNIQUE (tenant_id, ..., id)`.
- **Types.** Internal ids: `bigint GENERATED ALWAYS AS IDENTITY`. Hashes: `text` with
  `CHECK (value ~ '^[0-9a-f]{64}$')`. Git shas: `text` with a check for 40 or 64 hex characters
  (SHA-1 or SHA-256 repositories). Times: `timestamptz`, UTC. Money: `numeric(12, 6)` (a float
  loses cents when summed). Closed lists (statuses, categories, kinds): `text` + `CHECK (... IN
  (...))`, not a Postgres `ENUM`, because adding a value to an `ENUM` is a harder migration.
- **INSERT only** means: the adapter has no `UPDATE` or `DELETE` for that table. **Write-once**
  means: one `UPDATE` from `NULL` to a value, guarded by `WHERE column IS NULL`.
- **No raw diff anywhere** (NFR-7, ADR-0003 §7.4). Stored: diff hash, diff size, verbatim evidence
  quotes of a few lines.

---

## 2. Tables

### 2.1 `tenants` — mutable

| Column | Type | Notes |
|---|---|---|
| `tenant_id` | `text` PK | Short slug, never changes. The first row is `local`, the value the ledger and cache key already use (`LOCAL_TENANT_ID`) |
| `display_name` | `text NOT NULL` | |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | |

Indexes: PK only. Queries: none beyond the FKs.

### 2.2 `repositories` — mutable

| Column | Type | Notes |
|---|---|---|
| `id` | `bigint` PK | |
| `tenant_id` | `text NOT NULL` FK → `tenants` | |
| `host` | `text NOT NULL` CHECK `IN ('github')` | Second host: PRD OQ-10 |
| `external_id` | `bigint NOT NULL` | GitHub `repository.id` from the payload: stays the same after a rename |
| `full_name` | `text NOT NULL` | `owner/name`; updated when GitHub reports a rename |
| `created_at` | `timestamptz NOT NULL` | |

- `UNIQUE (tenant_id, id)` — target of composite FKs.
- `UNIQUE (host, external_id)` — query: *webhook delivery → which repository and tenant* (one
  repository belongs to one tenant).

### 2.3 `source_documents` — mutable

| Column | Type | Notes |
|---|---|---|
| `id` | `bigint` PK | ARCHITECTURE §10 calls it `document_id` |
| `tenant_id` | `text NOT NULL` | |
| `name` | `text NOT NULL` | Registered name (ADR-0017). For a `prd:` file: the repository path |
| `kind` | `text NOT NULL` CHECK `IN ('docx', 'markdown', 'jira')` | `jira` built in revision `0007` (ADR-0021): the document is named `jira:{KEY}` |
| `repository_id` | `bigint NULL`, FK `(tenant_id, repository_id)` → `repositories` | Set only for a `prd:` file in a repository |
| `next_requirement_number` | `integer NOT NULL DEFAULT 1` | Counter for `REQ-NNN` (ADR-0014: never reused, `max + 1` across all versions). Read and raised in the same transaction with `SELECT ... FOR UPDATE` |
| `created_at` | `timestamptz NOT NULL` | |

- `UNIQUE (tenant_id, id)`.
- `UNIQUE (tenant_id, name) WHERE repository_id IS NULL` — query: *PR check loads the approved list
  by name inside the tenant* (ADR-0017), and `prdrift ingest --name`.
- `UNIQUE (tenant_id, repository_id, name) WHERE repository_id IS NOT NULL` — query: *a `prd:` entry of
  `.prdrift.yml` → its document* (the sandbox flow of today).

### 2.4 `snapshots` — INSERT only

| Column | Type | Notes |
|---|---|---|
| `id` | `bigint` PK | |
| `tenant_id` | `text NOT NULL` | |
| `source_document_id` | `bigint NOT NULL`, FK `(tenant_id, source_document_id)` | |
| `version_number` | `integer NOT NULL` | 1, 2, 3 … per document, in ingest order |
| `source_kind` | `text NOT NULL`, the same CHECK as `kind` | Copy of the kind at that moment |
| `source_name` | `text NOT NULL` | File name, for people |
| `source_hash` | `text NOT NULL` (sha256) | Hash of the original bytes: "convert again?" (F-02) |
| `content_hash` | `text NOT NULL` (sha256) | Hash of the Markdown: "extract again?" (F-02) |
| `source_revision` | `text NULL` | Revision id from Google Docs etc. (M7); `NULL` for files |
| `markdown` | `text NOT NULL` | The snapshot itself |
| `anchors` | `jsonb NOT NULL` | List of `Anchor` (`domain/models.py`) |
| `comments` | `jsonb NOT NULL` | List of `DocComment`; see difference D-2 |
| `created_at` | `timestamptz NOT NULL` | |

- `UNIQUE (tenant_id, id)`.
- `UNIQUE (tenant_id, source_document_id, id)` — target of the pinned FK from `requirement_sets` (§1).
- `UNIQUE (tenant_id, source_document_id, version_number)` — query: *latest snapshot of a document*
  (`ORDER BY version_number DESC LIMIT 1`).
- `INDEX (tenant_id, source_hash)` — query: *same file bytes again → reuse the snapshot*
  (`find_snapshot_by_source_hash()`, now a scan of every `snapshot.json`).

### 2.5 `requirement_sets` — INSERT only

One extraction result: one snapshot × one extraction prompt version × provider × model (the cache
key of `load_requirements()` today).

| Column | Type | Notes |
|---|---|---|
| `id` | `bigint` PK | |
| `tenant_id` | `text NOT NULL` | |
| `snapshot_id` | `bigint NOT NULL` | |
| `source_document_id` | `bigint NOT NULL` | Copy from the snapshot, so "approved set of a document" needs no join |
| `extraction_prompt_version` | `text NOT NULL` | |
| `provider`, `model` | `text NOT NULL` | |
| `extraction_run_id` | `uuid NULL` | Ledger `run_id` of the extraction call, for its cost |
| `created_at` | `timestamptz NOT NULL` | |

No approval columns: revision `0001` had `approved_by`, `approved_at`, `approval_source` and a
"last approved set" index; revision `0002` dropped them, because a person decides on each
requirement, not on a set (ADR-0018, §2.15).

- FK `(tenant_id, source_document_id, snapshot_id)` → `snapshots (tenant_id, source_document_id, id)`:
  one FK for both columns, so the copied document id always is the snapshot's document (§1).
- `UNIQUE (tenant_id, id)`.
- `UNIQUE (tenant_id, snapshot_id, extraction_prompt_version, provider, model)` — query: *requirements
  already extracted for this key → 0 LLM calls* (`load_requirements()`).

### 2.6 `requirements` — INSERT only

| Column | Type | Notes |
|---|---|---|
| `id` | `bigint` PK | |
| `tenant_id` | `text NOT NULL` | |
| `requirement_set_id` | `bigint NOT NULL`, FK `(tenant_id, requirement_set_id)` | |
| `req_id` | `text NOT NULL` CHECK `~ '^REQ-\d{3,}$'` | Display id, carried over by `quote_key` (ADR-0014). Three **or more** digits: the counter never reuses a number, so a long-lived document passes `REQ-999`. `REQ_ID_PATTERN` in `domain/models.py` (used by `Requirement`, `RequirementStatus` and the HTTP API) is the same `[0-9]{3,}` |
| `quote_key` | `text NOT NULL` (sha256) | Identity across versions |
| `position` | `integer NOT NULL` | Order in the document (display order is not the number) |
| `text`, `quote` | `text NOT NULL` | |
| `anchor_id` | `text NULL` | |
| `category` | `text NOT NULL` CHECK `IN ('functional','limit','ui','data','security','other')` | |
| `critical`, `ambiguous` | `boolean NOT NULL` | |
| `ambiguity_reason` | `text NULL` | |
| `phase` | `integer NOT NULL DEFAULT 1` CHECK `>= 1` | |

- `UNIQUE (tenant_id, id)`.
- `UNIQUE (tenant_id, requirement_set_id, id)` — target of the pinned FK from `requirement_statuses` (§1).
- `UNIQUE (requirement_set_id, req_id)` — one id once per set; query: *all requirements of a set in
  document order* uses it together with `position`.
- `INDEX (tenant_id, requirement_set_id, position)` — query: *load a set for a check or the CLI*.
- No unique on `quote_key` inside a set: one sentence can hold two atomic requirements.
- Carry-over of ids reads the accepted decisions (§2.15) and the last stored set (tens of rows
  each), so it needs no extra index.

### 2.7 `analysis_runs` — INSERT only

One row per run, written **once, when the run ends** (published, problem comment, or failed). The
start is in the log, not in the table, so the row never needs an `UPDATE`.

| Column | Type | Notes |
|---|---|---|
| `run_id` | `uuid` PK | The same id as in logs and the ledger (`new_run_id()`) |
| `tenant_id` | `text NOT NULL` | |
| `repository_id` | `bigint NULL`, FK | `NULL` for `prdrift check` from the CLI |
| `pull_request_number` | `integer NULL` | |
| `trigger` | `text NOT NULL` | Built: `opened`, `reopened`, `synchronize`, `ready_for_review`, `comment_command`, `decision_command`; `cli` comes with a CLI run record |
| `delivery_id` | `text NULL` | The webhook delivery that started it |
| `base_sha`, `head_sha` | `text NULL` (git sha) | `base_sha` = the newest commit of the base branch when the run read `.prdrift.yml` and the PRDs, not the PR's own `base.sha`, which can be older |
| `diff_hash` | `text NULL` (sha256) | The diff itself is not stored (NFR-7) |
| `diff_characters` | `integer NULL` | |
| `check_prompt_version` | `text NOT NULL` | NFR-10 |
| `provider`, `model` | `text NOT NULL` | |
| `outcome` | `text NOT NULL` CHECK `IN ('published', 'problem_comment', 'failed', 'skipped')` | |
| `error_type` | `text NULL` | Exception class name when `failed` |
| `made_llm_call` | `boolean NOT NULL` | |
| `masked_secret_counts` | `jsonb NOT NULL DEFAULT '{}'` | Secrets the filter masked before anything was sent, counted per kind, never a value (PRD NFR-6). Built in revision `0010` |
| `cost_usd` | `numeric(12,6) NULL` | Sum of the run's ledger entries kept in memory (`run_entries`), so a lost `llm_calls` row does not lower it; `NULL` = free provider, or a paid call without token counts |
| `started_at`, `finished_at` | `timestamptz NOT NULL` | |

- `UNIQUE (tenant_id, run_id)`.
- `INDEX (tenant_id, repository_id, pull_request_number, finished_at DESC)` — query: *runs of one PR,
  newest first* (support, and the "changed since the last check" history of PRD OQ-16). Built
  without `DESC` (`ix_analysis_runs_pull_request`): Postgres reads a B-tree index backwards just as
  fast.
- Built: `CHECK ((outcome = 'failed') = (error_type IS NOT NULL))`, git sha checks on both shas, a
  sha256 check on `diff_hash`. Written by webhook runs only: an event that asks for no check writes
  no row. Only a `published` run keeps its `run_document_checks` and statuses (what the PR was
  shown); a `failed` or `skipped` run keeps the row alone.

### 2.8 `run_document_checks` — INSERT only (new, see D-5)

One row per run × linked document: which approved set the PR was checked against.

| Column | Type | Notes |
|---|---|---|
| `id` | `bigint` PK | |
| `tenant_id` | `text NOT NULL` | |
| `run_id` | `uuid NOT NULL`, FK `(tenant_id, run_id)` → `analysis_runs` | |
| `requirement_set_id` | `bigint NOT NULL`, FK | |
| `cache_key` | `text NOT NULL` (sha256) | The exact-cache key used |
| `from_cache` | `boolean NOT NULL` | |
| `undocumented_behaviour` | `jsonb NOT NULL` | List of strings; becomes `findings` rows when that table is built |
| `code_selection` | `jsonb NULL` | Only for a check on retrieved code (ADR-0025): per `req_id` the hash, path, lines, changed mark and score of each chosen chunk, never its code. Built in revision `0014`; `NULL` for a check of the whole diff |

- `UNIQUE (tenant_id, run_id, requirement_set_id)`. A PRD named in two `.prdrift.yml` entries
  gives the same set twice in one run; the run keeps one check per set
  (`RunProgress.add_document_check()`), so the key never refuses the run's record.
- `UNIQUE (tenant_id, requirement_set_id, id)` — target of the pinned FK from `requirement_statuses` (§1).

### 2.9 `requirement_statuses` — INSERT only

| Column | Type | Notes |
|---|---|---|
| `id` | `bigint` PK | |
| `tenant_id` | `text NOT NULL` | |
| `run_document_check_id` | `bigint NOT NULL` | Gives the run |
| `requirement_set_id` | `bigint NOT NULL` | Copy of the check's set; the two FKs below make it equal to the requirement's set |
| `requirement_id` | `bigint NOT NULL` | |
| `status` | `text NOT NULL` CHECK `IN ('DONE','CONTRADICTED','MISSING','NOT_IN_THIS_PR','NOT_VERIFIED','NEEDS_DECISION')` | `NOT_VERIFIED` (ADR-0015) built in revision `0011` |
| `reason` | `text NOT NULL` | Model text, untrusted |
| `diff_quote` | `text NULL` | Verbatim diff lines = evidence quote (ADR-0016) |
| `evidence_file`, `evidence_symbol` | `text NULL` | ADR-0016; **not built**: added by the revision whose check prompt version returns them (AP-4) |

- FK `(tenant_id, requirement_set_id, run_document_check_id)` → `run_document_checks (tenant_id,
  requirement_set_id, id)` and FK `(tenant_id, requirement_set_id, requirement_id)` → `requirements
  (tenant_id, requirement_set_id, id)`: a status can only name a requirement of the very set its run
  checked against (§1). Without the shared column both FKs pass for a requirement of another set of
  the same tenant, and a PR report or a requirement's history would mix two sets.
- `UNIQUE (run_document_check_id, requirement_id)` — one status per requirement per check. Built
  tenant-first as `UNIQUE (tenant_id, run_document_check_id, requirement_id)`
  (`uq_requirement_statuses_check_requirement`), so it also serves the query below and replaces
  that index.
- `INDEX (tenant_id, run_document_check_id)` — query: *statuses of one run, to render or audit it*.
- A status whose requirement is not in the checked set is not stored: a requirement accepted
  earlier that the newest extraction lost (ADR-0018) is checked with its accepted content, but it
  has no row in that set for the pinned key. Logged at INFO; its history waits for
  `requirement_matches` (M7).
- `INDEX (tenant_id, requirement_id)` — query: *history of one requirement across PRs* (ADR-0016
  feature state, together with `pull_request_merges`, see "What waits").
- Built 2026-11-30, no new column: the living checklist reads the latest statuses of a document
  with one query over §2.3–§2.9 and a LEFT JOIN of §2.16 (`make_latest_statuses_query()`). It takes
  the newest run of each PR first and compares the PRs after that (ADR-0016).

### 2.10 `llm_calls` — INSERT only (the ledger)

Same fields as `LedgerEntry` (`application/accounting.py`), so `ledger.jsonl` can be loaded once.

| Column | Type |
|---|---|
| `id` | `bigint` PK |
| `tenant_id` | `text NOT NULL` |
| `run_id` | `uuid NOT NULL` — **no FK**, see D-6 |
| `called_at` | `timestamptz NOT NULL` (ledger `timestamp`) |
| `provider`, `model`, `prompt_name`, `prompt_version` | `text NOT NULL` |
| `model_version`, `stop_reason`, `error_type` | `text NULL` |
| `input_hash` | `text NOT NULL` (sha256) |
| `input_tokens`, `output_tokens`, `cache_read_input_tokens`, `cache_write_input_tokens` | `integer NULL` |
| `duration_ms` | `integer NOT NULL` |
| `cost_usd` | `numeric(12,6) NULL` |
| `ok` | `boolean NOT NULL` |
| `call_kind` | `text NOT NULL DEFAULT 'llm'` CHECK `IN ('llm', 'embedding')`: a run that embeds texts writes one row for its search queries and one for its code (ADR-0023). This and the two columns below are built in revision `0009` |
| `text_count` | `integer NULL`: how many texts an embedding row sent |
| `token_count_note` | `text NULL`: set when `input_tokens` is an estimate, says how it was made |

- `INDEX (tenant_id, run_id)` — query: *calls of one run* (support, audit). The PR comment footer
  does not read it: it sums the run's entries in memory.
- `INDEX (tenant_id, called_at)` — query: *totals per provider and model over a period*
  (`prdrift ledger`; later the budget per tenant and month, NFR-13).

### 2.11 `webhook_deliveries` — claimed, status updated, deleted by age

| Column | Type | Notes |
|---|---|---|
| `delivery_id` | `text` PK | `X-GitHub-Delivery`, a GUID, unique across GitHub |
| `tenant_id` | `text NOT NULL` | Known from the repository before the row is written |
| `repository_id` | `bigint NULL`, FK | |
| `event`, `action` | `text NOT NULL` / `NULL` | |
| `received_at` | `timestamptz NOT NULL` | First arrival; a new claim keeps it |
| `status` | `text NOT NULL`, CHECK `received` / `done` / `failed` | Built in revision `0006`; older rows became `done` |
| `updated_at` | `timestamptz NOT NULL` | Last claim, refresh by the live run (every 5 minutes) or finish |

- PK — query: *may this delivery run?* as one atomic step: `INSERT ... ON CONFLICT (delivery_id) DO
  UPDATE ... WHERE tenant_id = :tenant AND (status = 'failed' OR (status = 'received' AND
  updated_at < now - 15 minutes)) RETURNING delivery_id`; no row back = duplicate (AP-7). A `done`
  row and a fresh `received` one are duplicates. The run sets `done` or `failed` at its end.
- `INDEX (received_at)` — query: *delete deliveries older than 30 days* (replaces
  `MAX_SEEN_DELIVERIES`).
- The PK is not tenant-first on purpose: the id is global, and the dedupe must work before anything
  else is trusted. Every other query still filters by `tenant_id`.

### 2.12 `check_cache` — mutable (upsert), deleted by age

| Column | Type | Notes |
|---|---|---|
| `tenant_id` | `text NOT NULL` | |
| `cache_key` | `text NOT NULL` (sha256) | `make_check_cache_key()`; the tenant is inside the key too |
| `content_hash`, `diff_hash` | `text NOT NULL` | Key parts kept as columns: "drop every entry of prompt v5" becomes one `DELETE` |
| `extraction_prompt_version`, `check_prompt_version`, `provider`, `model` | `text NOT NULL` | |
| `check_result` | `jsonb NOT NULL` | `CheckResult` |
| `created_at`, `last_used_at` | `timestamptz NOT NULL` | |

- PK `(tenant_id, cache_key)` — query: *exact cache hit* (`load_cached_check_result()`); write:
  `INSERT ... ON CONFLICT DO UPDATE` (a damaged entry is overwritten, as today).
- A PR over the size cap has one entry per requirement, with the search model in its key (ADR-0025),
  so a run sent again pays only for the calls that failed.
- `INDEX (last_used_at)` — query: *delete entries unused for 90 days*.

### 2.13 Parallel runs of one PR — built (ADR-0019)

Found in review 2026-11-12. Background checks run in worker
threads with no lock, so two deliveries of one PR (a push and `/drift check`, a few seconds apart):

1. both miss the exact cache and both pay the model (same in `ingest_document()` for a new PRD
   version) — breaks AP-7 "billed once";
2. both find no PR comment on the first check and both create one — breaks F-14 "one comment";
3. an older head that finishes last overwrites the comment of a newer head.

Fix, in the database so it holds for any number of processes:

- **One run per PR at a time:** a Postgres advisory lock keyed by a hash of
  `(tenant_id, repository_id, pull_request_number)` around the whole run. The second run waits,
  then finds the cache entry (0 LLM calls) and updates the existing comment. **Chosen
  (2026-11-22, ADR-0019): a session-level lock on a connection of its own** (`pg_advisory_lock` /
  `pg_advisory_unlock` in `finally`), so no transaction stays open during the LLM call and a
  crashed process frees the lock with its connection; a hung call is bounded by the GitHub and
  LLM timeouts, and the wait by `lock_timeout` (30 minutes). No table. The claim row in a small
  `pull_request_locks` table with an expiry comes with the job queue and several workers: it also
  frees a PR whose worker hangs, and it works behind PgBouncer in transaction mode, where a
  session-level lock does not. The lock connection comes from an engine without a pool, so runs
  that hold locks never take the stores' connections.
- **Across PRs (built 2026-11-26, 2026-11-28):** an ingest also holds a lock of its document and of
  its source bytes, so two PRs that link one new PRD version extract it once (ADR-0019, amended).
- **No stale comment:** before publishing, the run re-reads the PR head; if it is no longer the
  checked `head_sha`, the run records `outcome = 'skipped'` and publishes no result; only a decision
  command is still answered.
- Test: two threads, one fake slow LLM client → exactly one LLM call and one comment.

### 2.14 `pull_request_comments` — mutable: upsert (revision `0004`, ADR-0020)

Found in review 2026-11-12. `GitHubClient.find_own_comment()` searched the PR conversation for our
marker and stopped after `MAX_COMMENTS_READ` (3000). If PRDrift first commented on a PR that
already had more than 3000 comments, our comment was never found again, and every later run created
a new one (a comment on every push). Every run of a large PR also read up to 30 pages. Owner
addition 2026-11-22: a changed result moves to a new comment at the bottom, the old one is
minimized as outdated, so the table also keeps the GraphQL id and the result fingerprint.

| Column | Type | Notes |
|---|---|---|
| `tenant_id` | `text NOT NULL` | |
| `repository_id` | `bigint NOT NULL`, FK `(tenant_id, repository_id)` | The row is created by the save if the PR was checked only against registered documents |
| `pull_request_number` | `integer NOT NULL` | |
| `comment_id` | `bigint NOT NULL` | GitHub REST id of our visible comment: `PATCH /issues/comments/{id}` |
| `node_id` | `text NOT NULL` | GitHub GraphQL id of the same comment: `minimizeComment` needs it |
| `result_fingerprint` | `text NOT NULL` (sha256) | sha256 of the body without run id and cost: the same value = the same result |
| `updated_at` | `timestamptz NOT NULL` | |

- PK `(tenant_id, repository_id, pull_request_number)` — query: *our comment on this PR* → one
  `PATCH` by id (same fingerprint) or minimize + `POST` (changed), no search. Read before and
  written after publishing, under the per-PR lock of §2.13.
- Fallback: no row yet (a PR commented before this table existed) or GitHub answers 404 (the
  comment was deleted) → search for the **newest** own comment with the marker, then store its
  id. If the search hits the limit without finding the marker, publish nothing and log an error
  instead of creating another comment.
- A failed minimize (no permission, GraphQL `errors`) → `PATCH` in place and a WARNING: never two
  visible PRDrift comments.
- Tests: a fake GitHub with 3001 comments and ours last, plus a stored id → one `PATCH`, no `POST`,
  no listing; a stored id that answers 404 → search, then `PATCH`; the limit hit without the
  marker → no `POST`; a changed fingerprint → minimize + one `POST`.

### 2.15 `requirement_decisions` — INSERT only (revision `0002`, ADR-0018)

A person's decision on one requirement content. The latest row per (document, `quote_key`,
`content_hash`) counts, so a person can change their mind and the audit keeps every decision. A
decision stays in force while its quote is in the PRD, also when the model words it differently
later (ADR-0018).

| Column | Type | Notes |
|---|---|---|
| `id` | `bigint` PK | |
| `tenant_id` | `text NOT NULL` | |
| `source_document_id` | `bigint NOT NULL`, FK `(tenant_id, source_document_id)` | |
| `requirement_set_id` | `bigint NOT NULL`, FK `(tenant_id, requirement_set_id)` | The set the person saw: which version they decided on |
| `quote_key` | `text NOT NULL` (sha256) | Identity of the requirement across versions |
| `content_hash` | `text NOT NULL` (sha256) | What a check is sent: text, quote, category, flags, phase; not the id, not the anchor |
| `decision` | `text NOT NULL` CHECK `IN ('accepted', 'not_a_requirement')` | Later values (defer to a phase, corrected wording) come at M5 |
| `requirement` | `jsonb NOT NULL` | The requirement exactly as decided, for the audit and the "before" of a reworded one |
| `decided_by` | `text NOT NULL` | GitHub login (`/drift approve`, `/drift reject`) or the user of the computer (`prdrift approve`) |
| `decided_at` | `timestamptz NOT NULL` | |
| `decision_source` | `text NOT NULL` CHECK `IN ('pr_command', 'cli')` | |
| `reason` | `text NULL` | Why it is not a requirement, when the person said it (at most 200 characters from a PR comment) |

- `UNIQUE (tenant_id, id)`.
- `INDEX (tenant_id, source_document_id, id)` — query: *every decision of a document, oldest first*
  (a PR check and `prdrift approve` read them all; tens of rows).
- Two decisions at once are both stored; the later one counts. Nothing is lost, so no lock.
- No unique key on (document, `quote_key`, `content_hash`): a changed mind is a new row.

### 2.16 `pull_request_merges` — INSERT only (revision `0005`, ADR-0016)

A PR merged into its base branch: the code it carried is part of the product now. With the statuses
of §2.9 it gives the feature state from merged evidence (ADR-0016). Written by a `pull_request`
delivery with `action = closed` and `merged = true`; it starts no check.

| Column | Type | Notes |
|---|---|---|
| `tenant_id` | `text NOT NULL` | |
| `repository_id` | `bigint NOT NULL`, FK `(tenant_id, repository_id)` | The row is created by the save if the PR was never checked |
| `pull_request_number` | `integer NOT NULL` | |
| `merged_at` | `timestamptz NOT NULL` | `pull_request.merged_at` from the payload |
| `merge_commit_sha` | `text NOT NULL` (git sha) | `pull_request.merge_commit_sha` |

- PK `(tenant_id, repository_id, pull_request_number)` — a PR is merged at most once; the write is
  `INSERT ... ON CONFLICT DO NOTHING RETURNING`, so a delivery sent again adds nothing (AP-7) and
  needs no `webhook_deliveries` row.
- Query: *merged PRs of a repository* and the join *statuses of merged PRs* (feature state, later).

### 2.17 `search_queries` — mutable: upsert (revision `0013`, ADR-0025)

The code search of a PR over the size cap looks for each requirement with its English text and code
keywords, written by one LLM call. The answer is kept, so the next run makes no call for it.

| Column | Type | Notes |
|---|---|---|
| `tenant_id` | `text NOT NULL` | |
| `query_key` | `text NOT NULL` (sha256) | `make_search_query_key()`: requirement text, prompt version, provider, model |
| `prompt_version`, `provider`, `model` | `text NOT NULL` | Key parts kept as columns, as in §2.12 |
| `english_text` | `text NOT NULL` | |
| `keywords` | `jsonb NOT NULL` | List of strings |
| `created_at` | `timestamptz NOT NULL` | |

- PK `(tenant_id, query_key)` — query: *the search query of this text*; write: `INSERT ... ON
  CONFLICT DO UPDATE`. No vector is stored: the query is embedded again in every run.

---

## 3. ER diagram

```mermaid
erDiagram
    tenants ||--o{ repositories : owns
    tenants ||--o{ source_documents : owns
    repositories ||--o{ source_documents : "prd file in repo"
    source_documents ||--o{ snapshots : "versions"
    snapshots ||--o{ requirement_sets : "extractions"
    requirement_sets ||--o{ requirements : contains
    source_documents ||--o{ requirement_decisions : "decisions per content"
    requirement_sets ||--o{ requirement_decisions : "decided in version"
    repositories ||--o{ analysis_runs : "PR checks"
    analysis_runs ||--o{ run_document_checks : "per document"
    requirement_sets ||--o{ run_document_checks : "checked against"
    run_document_checks ||--o{ requirement_statuses : produces
    requirements ||--o{ requirement_statuses : "status of"
    analysis_runs ||..o{ llm_calls : "run_id, no FK"
    repositories ||--o{ webhook_deliveries : receives
    tenants ||--o{ check_cache : owns
    repositories ||--o{ pull_request_comments : "our comment per PR"
    repositories ||--o{ pull_request_merges : "merged PRs"
    tenants ||--o{ search_queries : owns

    tenants {
        text tenant_id PK
        text display_name
    }
    repositories {
        bigint id PK
        text tenant_id FK
        bigint external_id
        text full_name
    }
    source_documents {
        bigint id PK
        text tenant_id FK
        text name
        bigint repository_id FK
        int next_requirement_number
    }
    snapshots {
        bigint id PK
        text tenant_id FK
        bigint source_document_id FK
        int version_number
        text source_hash
        text content_hash
        jsonb anchors
    }
    requirement_sets {
        bigint id PK
        text tenant_id FK
        bigint snapshot_id FK
        text extraction_prompt_version
    }
    requirement_decisions {
        bigint id PK
        text tenant_id FK
        bigint source_document_id FK
        text quote_key
        text content_hash
        text decision
    }
    requirements {
        bigint id PK
        text tenant_id FK
        bigint requirement_set_id FK
        text req_id
        text quote_key
    }
    analysis_runs {
        uuid run_id PK
        text tenant_id FK
        bigint repository_id FK
        int pull_request_number
        text head_sha
        text outcome
    }
    run_document_checks {
        bigint id PK
        uuid run_id FK
        bigint requirement_set_id FK
        bool from_cache
    }
    requirement_statuses {
        bigint id PK
        bigint run_document_check_id FK
        bigint requirement_set_id FK
        bigint requirement_id FK
        text status
        text diff_quote
    }
    llm_calls {
        bigint id PK
        text tenant_id FK
        uuid run_id
        numeric cost_usd
    }
    webhook_deliveries {
        text delivery_id PK
        text tenant_id FK
        timestamptz received_at
        text status
        timestamptz updated_at
    }
    check_cache {
        text tenant_id PK
        text cache_key PK
        jsonb check_result
    }
    pull_request_comments {
        text tenant_id PK
        bigint repository_id PK
        int pull_request_number PK
        bigint comment_id
        text node_id
        text result_fingerprint
    }
    pull_request_merges {
        text tenant_id PK
        bigint repository_id PK
        int pull_request_number PK
        timestamptz merged_at
        text merge_commit_sha
    }
    search_queries {
        text tenant_id PK
        text query_key PK
        text english_text
        jsonb keywords
    }
```

---

## 4. Differences from ARCHITECTURE §7, and why

| # | §7 says | This draft | Why |
|---|---|---|---|
| D-1 | `response_cache` | `check_cache`, key parts as columns | The name the code uses (`check_cache/`); columns make invalidation by prompt or model one `DELETE` |
| D-2 | `doc_comments` table with embedding | `snapshots.comments` JSONB | Nothing reads one comment on its own before M7 (conflicts), and nothing embeds comments yet. A table now = columns with no product behind them (AP-4) |
| D-3 | `snapshots`: "file key" | Markdown in a `text` column | No S3 before M7. A snapshot is tens of KB; Postgres stores it compressed (TOAST) |
| D-4 | `source_documents`: name, kind, location, feature | + `repository_id` for `prd:` files, + `next_requirement_number`; no `location`, no `feature` | `prd:` files stay supported (ADR-0017). The counter makes "never reused" safe under two parallel ingests (ADR-0014). `location` arrives with Drive links (M7), `features` with the tracker (M7) |
| D-5 | `analysis_runs`, `requirement_statuses`, `findings` | + `run_document_checks`; `findings` waits | One PR is checked against several documents; statuses need to know which approved set they belong to, and the cache hit is per document. Undocumented behaviour stays a JSON list until `findings` gets evidence and confidence |
| D-6 | `llm_calls` (ledger) | `run_id` without a FK to `analysis_runs` | Calls are written during the run, the run row at its end (INSERT only); `prdrift ingest` makes calls with no PR run at all |
| D-7 | `requirement_sets`: "per snapshot; approval" | Generation key (prompt version, provider, model), `source_document_id` copy; no approval columns since revision `0002` (decisions per requirement, §2.15) | Today one snapshot can have several extractions (another prompt or model, PRD F-15); the PR check reads the newest set and the decisions of the document |
| D-8 | `webhook_deliveries` (DynamoDB with TTL from M7 until 2026-12-13) | Postgres table, deleted after 30 days | The run claims the delivery in this table, also from M7; DynamoDB was cut (PRD 2.21.0, ARCHITECTURE §3) |
| D-9 | "All tables carry `tenant_id`" | + composite FKs `(tenant_id, id)`; `tenant_id` is a text slug | The FK pair makes a cross-tenant reference impossible, not only unlikely (AP-6). The slug keeps old ledger lines and cache keys (`local`) valid |
| D-11 | — | Copied parent ids pinned by a shared composite FK (`requirement_statuses.requirement_set_id`, `requirement_sets.source_document_id`) | Two paths to one parent must agree inside a tenant too; found in review 2026-11-12 (a status could name a requirement of another set) |
| D-10 | — | `data/sources/` copies are not moved to the database | A `prd:` file is read from the base commit on every check; the snapshot keeps what matters. Original `.docx` bytes are not stored (only `source_hash`); tracked-change write-back (Later, PRD F-29) re-reads the original |

---

## 5. What waits for later milestones

| Table or column | When | Trigger |
|---|---|---|
| `features` | M7 | tracker link |
| `doc_comments`, `tracker_comments` | M7 | conflicts |
| `requirement_matches` | M7 | PM-confirmed match when the quote changed |
| `findings` | not planned in a milestone yet | evidence + confidence + tier |
| `jobs` | M7 | SQS worker |
| `clarification_requests`, `decisions` | M5 | decision loop on the browser page |
| `conflicts`, `actions` | M7 | tracker comments and writes |
| `checklist_ticks` | Later | manual ticks of F-45; the checklist built in M3 needs no table |
| `test_cases` | M7 | |
| `figure_transcripts` | M7 | F-46 |
| `code_chunks`, `snapshot_sections` | none | code and its vectors live in memory for one run (decision 2 in §6); the PRD sections had a table until revision `0015`. A table with vectors that comes later keeps model name and revision next to each one (ADR-0022) |
| `feedback_signals` | M7 (GitHub App) | acceptance |
| `tenants.retain_diff`, `allowed_providers`, `tenant_llm_credentials` | when a tenant needs them | ADR-0003 §7.4, §7.6, §7.7 |
| Budget columns | M6 | PRD budget per PR |
| `repositories.installation_id` | M7 (GitHub App) | |
| Users, auth | M7 | JWT, OAuth |
| Row-Level Security policies + app database role | M7, before a second tenant | decision 3 in §6 |

---

## 6. Owner decisions (2026-11-11)

Filled in from the owner's answers.

1. **PRD OQ-5 — SQLAlchemy 2.0 + Alembic** (the PRD default, now decided). How it is used:
   2.0 style only (`select()`, typed `Mapped[...]` columns); lazy loading off (`raiseload`), so an
   N+1 query cannot happen unnoticed; Alembic autogenerate output is read and corrected by hand
   (it misses renames and some `CHECK` constraints); table classes live in the storage adapter,
   separate from the pydantic models in `domain/` (AP-2), so SQLModel is not used. Why: the market
   standard for Python services on PostgreSQL, and the key queries of §2 stay explainable as SQL
   (`ON CONFLICT` dedupe, last approved set) with `echo=True` and `EXPLAIN`.
2. **PRD OQ-11 — client code text lives only in memory, for one run** (the PRD default, now
   decided for M3). Retrieval is still built in full in M3: chunking, embeddings, hybrid
   search (vector + keyword), reranking. Only the lifetime changes: code chunks, their text and
   embeddings are built per check and dropped after it (in memory, or a temporary table that dies
   with the transaction); no permanent `code_chunks` table with code text. PRD sections
   (`snapshot_sections`) are our own derived data and stay a permanent pgvector table. Why: ADR-0003 §7.4 and NFR-7 (raw input is not
   persisted), and "we do not store your code" is a selling point for regulated buyers (data
   minimisation). Re-embedding a PR of tens of files costs seconds. Revisit only if M3
   measurements show re-embedding is slow or costly: then a TTL table keyed by
   `(tenant_id, repository_id, blob_sha)` can be added without changing the other tables.
   `snapshot_sections` (the client's PRD, not code) is not covered by this decision.
   **Since then:** the code part is built as decided, in memory. Hybrid search and reranking were
   measured and rejected (ADR-0025), `snapshot_sections` was built and dropped again (revision `0015`),
   and embedding 300 chunks through Cloudflare takes about 18 s, so no TTL table is needed.
3. **Postgres Row-Level Security (RLS) — later, at M7**, before a second real tenant. Until then
   tenant isolation (AP-6, NFR-8) rests on two layers: every adapter query takes `tenant_id`, and
   composite FKs `(tenant_id, id)` make a cross-tenant reference impossible; the NFR-8
   cross-tenant integration test (two tenants, every query) arrives with the tables (M2). Why
   later: with one tenant (`local`) RLS protects nothing yet, and it needs per-transaction
   `SET LOCAL app.tenant_id`, a separate non-owner database role for the app and tests, and
   session plumbing in SQLAlchemy — too much for the already full M2 database work (AP-4). M7 adds the
   policies on every table of §2 with the multi-tenant service on AWS.
