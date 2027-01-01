# Architecture — PRDrift (PRD ↔ PR drift checker)

**Version:** 2.19.2 · **Date:** 2026-12-31 · **Status:** accepted (target architecture)
**Owner:** Michael Dolzhansky · **Companion docs:** [`PRD.md`](PRD.md) v2.23.7 (what and why) ·
[`adr/`](adr/) (individual decisions)

This document describes the **target architecture at `v1.0.0` (May 2027)** and the path to it. Every
piece of code written since M1 lands in its final place in this structure. Deviations need an ADR (see §12). "Source PRD" = the client's requirement document.

---

## 1. Architectural principles

| # | Principle | What it means here | Source |
|---|---|---|---|
| AP-1 | **Workflow first, agent where it earns its place** | Flows are deterministic pipelines. The LLM judges inside fixed steps; an agentic ReAct loop is used only for `investigate` on uncertain items | Industry practice for LLM systems |
| AP-2 | **Functional core, imperative shell** | `domain/` is pure Python: no network, DB, files or SDKs | Unit tests in milliseconds |
| AP-3 | **Ports only where a second implementation exists** | A `typing.Protocol` only with ≥ 2 real implementations or a test fake; otherwise a plain function | ADR-0002, ADR-0003 §3.1 |
| AP-4 | **Record facts early, defer policies** | Ledger row per LLM call from M1; no policy fields without a product behind them | ADR-0003 §1 |
| AP-5 | **All external text is untrusted input** | Source PRD, tracker comments, PR diff and description never decide which tool is called | ADR-0003 §7.9 |
| AP-6 | **Tenant isolation by construction** | `tenant_id` in every table, cache key and query | ADR-0003 §7.2 |
| AP-7 | **Idempotency at every entry** | Same webhook delivery, same document revision, same PR head → processed and billed once | ADR-0003 §5 |
| AP-8 | **Grounded output only** | Every status and question quotes the source PRD and/or diff: each quoted line verbatim, lines in the middle of a code quote may be left out or written as `...`; code verifies the quotes (`POST /v1/checks` only the diff quote: it gets no PRD text) | ADR-0003 §3.2 |
| AP-9 | **Evals are the regression gate** | Prompt, model, retrieval or policy changes are judged by the eval report | PRD §12 |
| AP-10 | **Twelve-factor configuration** | Config and secrets from the environment; nothing secret in the repo | 12factor.net |
| AP-11 | **Humans decide disputed truth** | The system detects and asks; the PM decides; the decision is stored and executed. Writes to documents and trackers are drafts, comments or AI-marked tracked changes (tracked changes: Later, PRD F-29) | ADR-0004 |
| AP-12 | **Canonical snapshot, one-way sync** | Every source PRD is converted to a Markdown snapshot with anchors; all analysis reads the snapshot; re-read the original only on a detected change; writes go to the original, never to the snapshot | ADR-0004 |
| AP-13 | **Client code runs only in the client's environment** | We never run client code. Applies to any future generated tests (Later, PRD F-31): the developer's machine or the client's CI runs them | ADR-0005 |

---

## 2. System context (C4 level 1)

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart LR
    pm["Product manager"] -->|writes, comments| docs["Source PRD<br/>(docx, Google Docs)"]
    pm -->|answers questions, approves| trk["Tracker<br/>(Jira; Asana later)"]
    dev["Developer"] -->|opens PR, runs tests| gh["GitHub<br/>(PRs, Actions CI)"]
    lead["Eng lead / QA"] --> dash["Browser page<br/>(Streamlit; full dashboard later)"]
    pm --> dash
    docs -->|content, comments, revisions| dd["PRDrift"]
    trk -->|tasks, comments incl. Hebrew| dd
    gh -->|webhooks, diff| dd
    dd -->|PR comment, generated tests| gh
    dd -->|questions, subtasks, test cases| trk
    dd -->|comments| docs
    dd -->|prompts| llm["LLM providers<br/>(Anthropic, Bedrock; Groq/Cloudflare Workers AI/Ollama in dev)"]
    dd -->|code of a PR over the size cap| emb["Embedding providers<br/>(Cloudflare Workers AI; Voyage AI in the paid mode)"]
    dd -.->|traces| obs["Langfuse, CloudWatch"]
    agent["Other AI agents / IDEs"] -->|MCP: check PR, read checklist| dd
    dash --- dd
```

---

## 3. Containers (C4 level 2) — deployed state

The diagram shows the end of M7. The first deployment (M6, ADR-0028) is smaller: one container with the
demo page in Amazon ECS Express Mode (Fargate behind a load balancer with an HTTPS address), PostgreSQL
in the cloud (its own ADR), Langfuse, and a deploy from GitHub Actions. The REST API is not reachable from
outside until it has a login (M7). `web` exists only if it is needed (M8, PRD F-33); until
then the Streamlit page is the user interface.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TB
    gh["GitHub"] -->|webhook| apigw["API Gateway"]
    drive["Google Drive<br/>change notifications"] --> apigw
    apigw --> ingress["ingress (Lambda)<br/>verify, enqueue"]
    ingress --> sqs[["SQS jobs + DLQ"]]
    sched["scheduler (EventBridge)<br/>poll document revisions,<br/>reminders for blocked items"] --> sqs
    sqs --> worker["worker (ECS Fargate)<br/>document, PR, decision, test flows<br/>+ LangGraph"]
    worker --> pg[("RDS PostgreSQL + pgvector")]
    worker --> s3[("S3<br/>original files, snapshots")]
    worker --> llm["Bedrock / Anthropic"]
    worker --> emb["Cloudflare / Voyage AI<br/>embeddings for the code search"]
    worker --> gh
    worker --> trk["Jira<br/>(API or MCP)"]
    worker --> gdocs["Google Docs / Drive API"]
    api["api (FastAPI)"] --> pg
    web["web (one React screen,<br/>only if needed)"] -->|JWT| api
    mcp["mcp-server"] --> api
    worker -.-> lf["Langfuse"]
    worker -.-> dd["CloudWatch"]
```

| Container | Responsibility | Tech | First appears |
|---|---|---|---|
| `cli` | Local analysis, document ingestion, approval, checklist, ledger (evals have their own command, `python -m evals.run_evals`); local test generation Later (PRD F-31) | Python (`argparse`) | M1 |
| `api` | REST for the user interface and MCP; webhook endpoint until the Lambda ingress (M7); PM answers from the browser page | FastAPI, Pydantic | M2 |
| `worker` | Runs the four flows (§6) | Python; in-process tasks → SQS consumer; LangGraph from M5 | M2 → M7 |
| `ingress` | Verify signature, enqueue, answer < 2 s; never the duplicate decision | Lambda + API Gateway (SAM) | M7 |
| `scheduler` | Poll document revisions where push is unavailable; reminders for `NEEDS_DECISION` | APScheduler locally → EventBridge | M7 |
| `db` | System of record, cache, ledger, decisions; no vectors today (the vectors of the code search live in memory, ADR-0025) | PostgreSQL 17 + pgvector (extension kept, unused) | M2 |
| `object store` | Original files and snapshots per tenant | local folder → S3 | M1 → M7 |
| `mcp-server` | Expose `check_pr_drift` and `get_requirements_checklist` (ADR-0010) | MCP Python SDK | M5 → M7 |
| `demo` | Demo, then the page where a person decides and answers; the user interface of the prototype; on Streamlit Community Cloud from M4, at our own public URL from M6 | Streamlit | M4 → M6 |
| `web` | One screen: statuses and the decision queue, only if it is needed (M8). The full dashboard (coverage, approvals, manual ticks, reports; Next.js, Auth.js) is Later | React, TypeScript | M8 |

**Deduplication with SQS (from M7).** SQS delivers a message at least once, and the ingress
cannot know whether the worker finished a job. So the duplicate decision moves to the worker: it is
an idempotent consumer that claims the delivery id in `webhook_deliveries` (`received` → `done` /
`failed`; a new id is inserted, and a `failed` row or a stale `received` row is claimed again, by
one atomic `INSERT ... ON CONFLICT DO UPDATE ... WHERE ... RETURNING`), the same rule the
in-process run already uses (Alembic `0006`); a live run refreshes its `received` row every few
minutes, so only a dead run goes stale. The ingress only verifies the signature and enqueues. It keeps no filter by
delivery id alone: the redelivery of a failed or dead run has the same id, and it must reach the
worker to run again. No DynamoDB burst filter (cut 2026-12-13, PRD 2.21.0): a burst of copies is claimed once
by the same row.

---

## 4. Code structure (target)

The tree is the target. **Not built yet** (2026-12-24):

- `domain/`: `status.py`, `decisions.py`, `skip.py`, `triage.py`, `report.py`;
- `application/`: `resolve_decision.py`, `tests_manual.py`, the ports of `<port>.py`;
- `adapters/`: `llm/bedrock.py`, `documents/gdocs.py` and `diagrams.py`,
  `storage/s3_files.py`, `queue/`, `export/`, `observability/`, and everything marked "planned";
- `agent/`, `entrypoints/worker.py`, `lambda_ingress.py` and `mcp_server.py`, `demo/`, `web/`,
  `infra/`, `tests/contract/`;
- `docs/scaling_notes.md`, `docs/THREAT_MODEL.md`, the workflows `evals.yml` and `deploy.yml`, and every
  prompt except `extract_requirements`, `check_pr` and `rewrite_query`.

Some built files also name models or steps of a later milestone. The code as it is today, file by
file: [`FLOW.md`](FLOW.md).

```text
prdrift/
├── pyproject.toml / uv.lock       # deps, ruff, mypy, pytest, import-linter
├── README.md · LICENSE · CLAUDE.md · .env.example
├── alembic.ini · alembic/          # database migrations: env.py (URL from config, Base.metadata),
│                                   #   versions/NNNN_*.py (0001 = tenants … requirements)
├── docs/                           # PRD.md, PRD.ru.md, ARCHITECTURE.md, FLOW.md (as built),
│                                   #   USAGE.md (commands and settings), adr/,
│                                   #   scaling_notes.md, THREAT_MODEL.md (M7)
├── prompts/<name>/vN.md            # versioned prompts: extract_requirements, check_pr,
│                                   #   rewrite_query (search query of a requirement),
│                                   #   detect_conflicts, draft_question, draft_subtask,
│                                   #   manual_test_cases, generate_tests; Later: draft_prd_edit (F-29)
├── src/prdrift/
│   ├── domain/                     # PURE
│   │   ├── models.py               #   SourceDocument, Snapshot, Anchor, DocComment,
│   │   │                           #   ExtractedRequirement, Requirement,
│   │   │                           #   RequirementSet, CodeChange, Evidence, RequirementStatus,
│   │   │                           #   Finding, Conflict, ClarificationRequest, Decision, TestCase,
│   │   │                           #   TestRunResult, Tier, FigureTranscript
│   │   ├── diff.py                 #   unified diff parsing; noise filter over changed files,
│   │   │                           #   then one diff assembled from the kept ones (ADR-0015)
│   │   ├── file_kinds.py           #   file type → requirement categories it may hold (ADR-0015)
│   │   ├── unread_files.py         #   MISSING → NOT_VERIFIED when an unread file may hold it
│   │   ├── secret_filter.py        #   drops secret-store files, masks known secrets (NFR-6)
│   │   ├── code_chunks.py          #   CodeChunk, line windows, size limits, chunks shown as a
│   │   │                           #   diff of new files (ADR-0025)
│   │   ├── snapshot.py             #   anchor map, content hash, section splitting
│   │   ├── task_text.py            #   Jira card description (ADF) → Markdown, its "Done when" section (ADR-0021)
│   │   ├── requirement_review.py   #   decisions + newest list → in force, waiting, lost, ungrounded (ADR-0018)
│   │   ├── requirements.py         #   quote normalisation (shared with grounding), quote_key,
│   │   │                           #   ID assignment, cross-version matching result → diff
│   │   ├── status_rules.py         #   who may set which status: the model never sets
│   │   │                           #   NOT_IN_THIS_PR or NOT_VERIFIED (ADR-0024)
│   │   ├── status.py               #   allowed transitions of a status (state machine)
│   │   ├── decisions.py            #   decision → action mapping
│   │   ├── skip.py · triage.py · grounding.py · cost.py  # grounding: quote check used by the gate (B8)
│   │   ├── report.py               #   fix / finish / defer / discuss grouping
│   │   ├── pull_request_comment.py #   PR comment Markdown: marker, status table, escaped model text,
│   │   │                           #   result fingerprint without run id and cost (F-14, ADR-0020)
│   │   ├── checklist.py            #   living checklist: approved requirements + latest statuses
│   │   │                           #   (decisions and manual ticks planned, ADR-0010)
│   │   └── checklist_markdown.py   #   the checklist as Markdown: CLI page, section of the PR comment
│   ├── application/
│   │   ├── llm_client.py           #   port: LLMClient + LLMAnswer and its errors (ADR-0013)
│   │   ├── snapshot_store.py       #   port: SnapshotStore + ExtractionKey, RequirementSet (M2)
│   │   ├── check_cache.py          #   port: CheckCache + CheckCacheKey, make_check_cache_key() (M2)
│   │   ├── storage_errors.py       #   StorageWriteError: a write a paid run can live without
│   │   ├── pull_request_lock.py    #   port: PullRequestLock, one run per PR, one ingest per document and source (ADR-0019)
│   │   ├── publisher.py            #   ports: Publisher + PullRequestCommentStore, PullRequestComment
│   │   │                           #   (one visible PR comment, stored by id; ADR-0020)
│   │   ├── embedder.py             #   port: Embedder + SearchEmbedders (query and passage embedder
│   │   │                           #   of one model), cosine_similarity(), rank_by_similarity()
│   │   ├── code_chunker.py         #   port: CodeChunker, a function (path, text) → chunks
│   │   ├── search_queries.py       #   port: SearchQueryCache + the search query of a requirement:
│   │   │                           #   English text + code keywords (LLM, via accounting; ADR-0025)
│   │   ├── diff_source.py          #   port: DiffSource + the code host errors
│   │   ├── run_history.py          #   port: RunHistory + RunRecord: PR runs, merges, latest statuses (Postgres only)
│   │   ├── <port>.py               #   one file per later port: SourceDocumentStore, Tracker,
│   │   │                           #   Repository, JobQueue, FileStore
│   │   ├── ingest_document.py      #   flow A: fetch → changed? → convert → extract → diff versions
│   │   ├── extract_requirements.py #   PRD text → requirements (LLM, via accounting), used by flow A
│   │   ├── task_documents.py       #   TrackerTask → snapshot of a Jira card (ADR-0021)
│   │   ├── requirement_decisions.py #  /drift approve and /drift reject (ADR-0018)
│   │   ├── living_checklist.py     #   loads the approved list and the statuses for the checklist
│   │   ├── prompt_loader.py        #   reads prompts/<name>/vN.md
│   │   ├── check_pr.py             #   flow B: one check call + the status gate
│   │   ├── pull_request_diff.py    #   the PR's filtered diff, whole or assembled (ADR-0015)
│   │   ├── pull_request_chunks.py  #   changed files at the head → chunks and vectors, in memory
│   │   ├── code_selection.py       #   the nearest chunks of each requirement (dense search)
│   │   ├── retrieved_code.py       #   check of a PR over the size cap, one call per requirement
│   │   ├── resolve_decision.py     #   flow C
│   │   ├── tests_manual.py          #   flow D (automated tests: Later, ADR-0005)
│   │   ├── ingest_webhook.py       #   shared by FastAPI route and Lambda
│   │   ├── webhook_events.py       #   GitHub payload models read by triggers and ingest_webhook
│   │   ├── triggers.py             #   decide_trigger(): does this event start a check
│   │   ├── link_pull_request.py    #   find_linked_documents(): PRDs by changed files;
│   │   │                           #   find_task_key(): Jira card by the branch name (ADR-0021)
│   │   └── accounting.py           #   ledger wrapper for every LLM call, AccountedEmbedder for
│   │                               #   the embeddings of a run; port Ledger + JsonLinesLedger
│   ├── adapters/
│   │   ├── llm/                    #   ollama_client.py, openai_compat.py (Ollama/Groq/OpenAI/Cloudflare),
│   │   │                           #   anthropic_client.py, bedrock.py; factory.py (provider name → client),
│   │   │                           #   json_text.py (strip a code fence), call_log.py (one log line per call)
│   │   ├── documents/              #   markdown_reader.py, docx_reader.py (→ snapshot + comments),
│   │   │                           #   snapshot_readers.py (file suffix → reader),
│   │   │                           #   gdocs.py (read, comment),
│   │   │                           #   diagrams.py (Mermaid / PlantUML text → figure transcript, ADR-0011, M7)
│   │   ├── trackers/               #   jira.py (reads one card; full adapter M7, ADR-0028); Later: asana.py, github_issues.py
│   │   ├── vcs/                    #   local_git.py, github.py (diff, changed files with per-file
│   │   │                           #   patches, comments by stored id + GraphQL minimize,
│   │   │                           #   check runs; ADR-0015, ADR-0020)
│   │   ├── retrieval/              #   tree_sitter_chunker.py (functions, classes, methods; line
│   │   │                           #   windows for other languages), cloudflare_embedder.py and
│   │   │                           #   voyage_embedder.py (code search, free and paid mode),
│   │   │                           #   factory.py (mode → SearchEmbedders, ADR-0025),
│   │   │                           #   sentence_transformers_embedder.py (on the CPU, default
│   │   │                           #   BAAI/bge-m3, experiments only, ADR-0022)
│   │   ├── storage/                #   postgres.py (SQLAlchemy table classes *Row + PostgresSnapshotStore;
│   │   │                           #   migrations in alembic/ at the root), postgres_records.py (ledger,
│   │   │                           #   check cache, search queries, webhook deliveries, PR
│   │   │                           #   comments, run history), local_files.py (+ LocalFileStore,
│   │   │                           #   FileCheckCache, FileSearchQueryCache, FileDeliveryLog,
│   │   │                           #   FilePullRequestCommentStore), pull_request_locks.py (locks per PR,
│   │   │                           #   document and source, ADR-0019), delivery_status.py, factory.py (PRDRIFT_STORAGE → stores,
│   │   │                           #   one engine per URL), s3_files.py
│   │   ├── queue/                  #   inprocess.py, sqs.py
│   │   ├── export/                 #   planned: csv_testrail.py, csv_qase.py, report_markdown.py,
│   │   │                           #   evidence_csv.py, evidence_markdown.py (F-40)
│   │   └── observability/          #   langfuse.py, otel.py, logging.py
│   ├── agent/                      # LangGraph: graph.py (flows B+C with interrupts), tools.py (read-only)
│   ├── entrypoints/                # cli.py, api/, worker.py, lambda_ingress.py, mcp_server.py
│   │   └── api/                    #   app.py (app, lifespan, include routers); one APIRouter per
│   │                               #   topic: health.py, checks.py, webhooks.py; dependencies.py
│   │                               #   (Depends: settings, LLM client factory, GitHub client)
│   └── config.py                   # os.environ settings (run mode, provider, timeout, code
│                                   #   search mode, chunks per requirement; ADR-0013),
│                                   #   DATA_DIR; .prdrift.yml → RepositoryConfig (PyYAML + Pydantic)
├── evals/                          # case_format.py, base_pair.py + bases/ (correct PRD + code),
│                                   #   mutations.py, generator.py, cases/; run_evals.py,
│                                   #   case_result.py, matching.py, metrics.py, report.py,
│                                   #   results/ (raw, git-ignored), reports/ (full runs, committed)
├── tests/                          # conftest.py (data/ → tmp_path; API dependency overrides and
│                                   #   settings cache reset per test), fakes.py (typed fakes of the ports),
│                                   #   unit/, contract/, integration/ (real git; Postgres via
│                                   #   PRDRIFT_TEST_DATABASE_URL: conftest.py migrates once and
│                                   #   rolls back each test; a service container in CI)
├── cases/                          # hand-labelled PRD, diffs, expected statuses with the reason
│                                   #   of each label; a test keeps them equal to evals/cases/
├── scripts/                        # check_docs_sync.py (PRD.md ↔ PRD.ru.md), download_grammars.py
│                                   #   (tree-sitter), select_pull_request_code.py (manual check)
├── data/                           # git-ignored, the file storage (default): ledger.jsonl,
│                                   #   webhook_deliveries.jsonl, check_cache/, search_queries/,
│                                   #   pull_request_comments/, sources/ (PRD copies, in both
│                                   #   storages), snapshots/<content_hash>/snapshot.json,
│                                   #   snapshot.md, requirements/<prompt>__<provider>__<model>.json
├── demo/streamlit_app.py           # from M4, the user interface of the prototype
├── web/                            # one React screen (M8), only if needed
├── infra/                          # SAM template, Dockerfiles, compose.yaml
├── experiments/                    # measurements and spikes, not imported by src/
└── .github/workflows/              # ci.yml; planned: evals.yml (smoke gate on PR), deploy.yml
```

**Dependency rule** (checked by import-linter in CI; the contracts are in `pyproject.toml`): a layer
imports only from the layers below it, `entrypoints → adapters → application → config → domain`;
`adapters` implement the ports of `application`; the later `agent` imports `application` and
`domain`. `domain` and `application` import no I/O library; nothing in `src/` imports `experiments`
or `evals` (tests may).

**Ports and why each exists** (AP-3): `LLMClient` — several providers since M1; `SnapshotStore` — local
files, Postgres (M2; snapshots and requirement sets); `CheckCache` and `Ledger` — local files,
Postgres (M2; the exact cache and the LLM ledger); `SearchQueryCache` — local files, Postgres (M3;
the search query of a requirement, ADR-0025); `PullRequestLock` — a lock per PR, document and source
bytes in one process, a Postgres advisory lock (M2, ADR-0019; a claim row with an expiry when the
queue has several workers); `PullRequestCommentStore` — local files, Postgres (M2, ADR-0020: our
comment of each PR by id); `RunHistory` — Postgres and a test fake (file storage keeps no history,
so it has no checklist); `SourceDocumentStore` — Markdown, docx, Google Docs; `Tracker` — Jira now;
GitHub Issues or Asana Later (until the second tracker, Jira's one read of a card is a plain
`TrackerTask` and a reader function passed in by the entry point, ADR-0021); `Embedder` — for the
code search `Qwen3-Embedding-0.6B` through Cloudflare (free mode, default) or `voyage-4` (paid
mode), chosen by `PRDRIFT_CODE_SEARCH_MODE`, one model per index (ADR-0023, ADR-0025); for the
experiments a local sentence-transformers model (default `BAAI/bge-m3`, ADR-0022); a test fake;
`CodeChunker` — a function type: the tree-sitter chunker and test fakes; `DiffSource` — local git,
GitHub; `Publisher` — GitHub PR comment, the full dashboard Later (until then both ports have one adapter
and get their test fakes with the webhook flow); `JobQueue` — in-process, SQS; `FileStore` — local
files, S3; `Repository` — Postgres + in-memory fake for tests. `triage`, `grounding`, `skip` stay
plain functions, as do the decision-model insertion points `is_relevant` (code chunk ↔ requirement)
and `is_decision_comment` (ADR-0006). A `DecisionModel` port appears with the cascade (M7) only if Jev, Laya,
Ollama System One or another decision model ships next to own rules.

---

## 5. Domain model

| Model | Key fields | Notes |
|---|---|---|
| `SourceDocument` | tenant, `name` (unique per tenant, ADR-0017), kind (`docx`, `markdown`, `jira`; `gdoc` planned), location, feature | PDF not accepted (PRD NG-4); `jira` = the "Done when" section of one card (ADR-0021) |
| `Snapshot` | document, `content_hash`, `source_revision`, Markdown text, `anchors` (id → original location/URL), `comments[]`, `figures[]` | Immutable; new revision → new snapshot |
| `DocComment` / `TrackerComment` | author, time, text, language, anchor or task link | Hebrew allowed |
| `FigureTranscript` | figure id, anchor, caption, `image_hash`, method (`text`; `xml` and `vision` Later), Mermaid text, `facts[]`, `ai_transcribed` | PRD F-46, ADR-0011; reused by `image_hash` |
| `Requirement` | `req_id` (a counter assigned by code, never reused; ADR-0014), `quote_key` (sha256 of the normalised quote = identity across versions; two requirements of one quote are told apart by their text), text, `quote`, `anchor`, category (list: PRD F-03), `critical`, `ambiguous` + reason, `phase` | The model returns `ExtractedRequirement` (no `req_id`, `quote_key`, anchor); code adds them |
| `RequirementSet` | snapshot, requirements | one extraction; a person decides on each requirement (`RequirementDecision`, ADR-0018) |
| `RequirementDecision` | requirement content, `accepted` or `not_a_requirement`, who, when | PR checks use accepted requirements only (F-04); a requirement whose quote is not in the snapshot is never checked, also when accepted |
| `RequirementStatus` | `DONE`, `CONTRADICTED`, `MISSING` (reason: related code changed / no related code), `NOT_IN_THIS_PR` (set by a person only, ADR-0024), `NOT_VERIFIED` (evidence may sit in unread files, ADR-0015), `DEFERRED(phase)`, `NEEDS_DECISION` | Per requirement per PR; `DONE` keeps evidence (quote and head sha; file and symbol planned). Feature state = latest `DONE` / `CONTRADICTED` from a merged PR, by merge time; inside one PR only its newest run counts; other statuses never change it (ADR-0016) |
| `CodeChunk` | path, symbol name, kind (`function`, `method`, `class`, `top_level`, `window`), lines, text | Only for a PR over the size cap, in memory for one run; the run history keeps hash, path, lines and score of the chosen chunks, never code (ADR-0025) |
| `Finding` | kind (`CONTRADICTION`, `MISSING`, `UNDOCUMENTED_BEHAVIOUR`), requirement?, evidence (PRD quote + diff lines), confidence, tier | |
| `Conflict` | requirement, sources in disagreement (PRD anchor, comment, decision, code), summary | Produced by flow B or A |
| `ClarificationRequest` | conflict or ambiguity, question, options, links, addressee, status (`open`, `answered`, `expired`) | Shown on the browser page (M5), posted to the tracker too (M7) |
| `Decision` | request, chosen option (`FIX_CODE`, `CHANGE_PRD`, `WAIT`, `DEFER(phase)`), author, time, note | Append-only log |
| `TestCase` | `req_id`, title, steps, data, expected result, kind (`manual`, `auto`) | |

---

## 6. Flows

### A. Document ingestion (`application/ingest_document.py`)

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    A1[Trigger: document registered, link added, Drive notification,<br/>scheduler poll, or manual] --> A2{Revision / hash changed?}
    A2 -- no --> A0[Stop: reuse snapshot and requirements<br/>zero LLM tokens]
    A2 -- yes --> A3[Fetch original → FileStore]
    A3 --> A4[Convert to Markdown snapshot<br/>+ anchors + comments + figure transcripts]
    A4 --> A5[Extract requirements<br/>structured output, quotes verified by gate]
    A5 --> A6{Previous version exists?}
    A6 -- yes --> A7[Match requirements by meaning → keep IDs<br/>added / changed / removed]
    A7 --> A8[Mark affected PRs for re-check]
    A6 -- no --> A9
    A8 --> A9[Ambiguities → clarification requests]
    A9 --> A10[Await approval of the requirement set]
```

**Built today:** a manual `prdrift ingest` (a file or `--jira {KEY}`) and a PR check that reads a
repository file or a Jira card. From the hash check to the save the flow runs under a lock per
document, so one new version is extracted and billed once (ADR-0019). Ids are kept by the quote
hash, and by the text for two requirements of one sentence (ADR-0014). Matching by meaning, marking
PRs for a re-check, clarification requests, Drive notifications and the scheduler are planned.

### B. PR check (`application/check_pr.py`; LangGraph from M5)

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    B1[PR event / `/drift check` / dashboard] --> B2[PR → task → approved RequirementSet]
    B2 --> B3[Changed files → drop ignored paths and noise<br/>→ assemble diff from merge base, ADR-0015]
    B3 --> B4{Exact cache hit?}
    B4 -- yes --> B11
    B4 -- no --> B5[Structural skip → MISSING, no LLM call]
    B5 --> B6[PR over the size cap: find the code of each requirement<br/>dense search, 20 chunks, ADR-0025]
    B6 --> B7[Triage → batch per tier → LLM statuses with quotes]
    B7 --> B8{Gate: both quotes, paths, lines}
    B8 -- fail / uncertain / critical --> B9[Escalate once: expert tier or investigate ReAct]
    B9 --> B8b{Gate} -- fail --> B10n[NEEDS_DECISION]
    B8 -- pass --> B10
    B8b -- pass --> B10[Undocumented behaviour; conflicts vs tracker comments and decision log]
    B10n --> B10
    B10 --> B11[Persist run, statuses, findings, ledger]
    B11 --> B12[Publish: one PR comment; conflicts → flow C]
```

**Built today:** the PR is linked by the Jira key in its branch name or by the paths in
`.prdrift.yml`, read at the newest commit of the base branch (B2). `ignored_paths` and the noise
filter drop files, and the diff is assembled from the file list when GitHub refuses it whole or
`ignored_paths` is set (B3). Secrets in the diff and in the searched code are masked before that
code is sent; the text of a PRD or a Jira card is sent as it is (§8). A filtered diff up to 200,000
characters goes to one model call per document; a larger PR gets one call per requirement on the
code the search found for it (B6), and undocumented behaviour is not judged for it. The gate
verifies the quotes (B8), and a `MISSING` that may sit in a file nobody read becomes `NOT_VERIFIED`
(ADR-0015). The exact cache, the run history and the PR comment work; the comment carries the living
checklist as a collapsed section. B5, the triage of B7, the escalation (B9) and the conflict checks
are planned.

### C. Decision loop (`application/resolve_decision.py`; LangGraph `interrupt`)

Planned, nothing of this flow is built yet. M5 builds it without a tracker: the question is shown on the
browser page, the person answers there, and the check goes on; the actions are `DEFER(n)` and `WAIT`. Tracker
comments, subtasks, conflicts, the digest, reminders and the limits come in M7 (ADR-0028). Until the rules of phases
are decided (PRD OQ-15, M7), a deferred requirement is not checked until a person brings it back by hand.

1. A conflict or ambiguity creates a `ClarificationRequest`: every quote, a link per source,
   numbered options. Posted as a tracker comment mentioning the PM and shown on the browser page.
   The graph pauses (human in the loop). Anti-fatigue (PRD F-21, R-15): ≤ 3 questions per PR, the
   rest batched; one daily digest per PM; expiry with default `WAIT`.
2. The PM answers with an option number, a reaction or a button on the page; a free-text reply is
   interpreted and confirmed back before anything is written. The answer is stored as a `Decision`.
3. Deterministic action per decision: `FIX_CODE` → developer subtask with the exact change and
   evidence; `DEFER(n)` → requirement phase set; `WAIT` → item blocked, the scheduler reminds (M7);
   `CHANGE_PRD` → in the prototype the PM edits the original and flow A picks up the new
   version; an AI-marked edit is Later (PRD F-29, cut 2026-12-13). Its design: a `docx_writer`
   tracked change authored "PRDrift (AI)", or for Google Docs a
   visible Docs API edit after dashboard approval, highlighted and labelled as an approved AI edit
   (ADR-0007; the APIs cannot create suggestions or anchored comments). The decision stores a
   hash of the passage the PM saw. A Docs revision id cannot be kept for later: Google guarantees it
   for 24 hours only and for the user who read it. So right before the edit the worker reads the
   document again with the PM's token: the passage unchanged → the edit is sent with
   `writeControl.requiredRevisionId` = that fresh revision, so a change in the seconds between the
   read and the write rejects it; the passage changed, or the write is rejected → no automatic
   retry, a new `ClarificationRequest` shows the PM the changed passage and asks again. The
   resulting document change re-enters flow A.
4. Later checks read the decision log first — the same question is never asked twice.

### D. Tests (`application/tests_*.py`)

Planned, nothing of this flow is built yet.

- **Manual:** per requirement → `TestCase` → CSV (TestRail, Qase) and/or tracker subtasks.
- **Automated tests: outside the prototype** (PRD F-31, Later). The design — generated on request,
  never committed, run only in the developer's or client's environment, JUnit XML report per
  `REQ-ID` — is kept in ADR-0005 for when the feature is picked up.

---

## 7. Data model (PostgreSQL)

All tables carry `tenant_id`. Raw diffs not stored unless `retain_diff`.

| Table | Purpose | Mutability |
|---|---|---|
| `tenants`, `repositories`, `features` | clients, repos, feature ↔ document ↔ tracker project | mutable |
| `source_documents` | name (unique per tenant, ADR-0017), kind, location, feature | mutable |
| `snapshots` | hash, source revision, Markdown, anchors (JSONB), file key | INSERT only |
| `doc_comments`, `tracker_comments` | text, author, language, anchor/link, embedding | INSERT only |
| `requirement_sets`, `requirements`, `requirement_decisions` | per snapshot; stable `req_id`; a decision per requirement content | new version = new rows; decisions INSERT only |
| `requirement_matches` | old ↔ new requirement across versions, confirmed by PM | INSERT only |
| `jobs` | operational queue state | mutable |
| `analysis_runs` | audit: PR, head sha, snapshot, versions, cost, latency, counts of masked secrets | INSERT only |
| `requirement_statuses`, `findings` | per run; statuses keep evidence (file, symbol, quote, head sha; ADR-0016) | INSERT only |
| `pull_request_merges` | repository, PR number, merge time, merge sha; written by the `closed` + `merged` delivery (ADR-0016) | INSERT only |
| `pull_request_comments` | our one visible comment per PR: REST id, GraphQL node id, result fingerprint (ADR-0020) | mutable (upsert) |
| `conflicts`, `clarification_requests` | open questions and their evidence | status mutable |
| `decisions` | PM decisions | INSERT only |
| `actions` | action records: idempotency key, kind, target, state (`pending` → `done` / `unknown`), external id (subtask id, comment id, document revision) | state mutable, one row per key |
| `test_cases` | manual test cases per requirement | INSERT only |
| `checklist_ticks` | manual "done" claims per requirement (who, when, note); verified or flagged by later runs (ADR-0010) | INSERT only |
| `figure_transcripts` | per `image_hash` (or text-block hash): method, Mermaid, facts, model, prompt version (ADR-0011) | INSERT only; reused while the hash is unchanged |
| `llm_calls` | ledger: every LLM call, and up to two rows per run for its embeddings, search queries and code (ADR-0023) | INSERT only |
| `search_queries` | the code search query of a requirement text (English text + keywords), keyed by the hash of text, prompt version, provider and model (ADR-0025) | mutable (upsert) |
| `response_cache` | exact cache: tenant, snapshot hash, hash of the accepted requirement list, diff hash, prompt versions, provider, model; over the size cap one requirement and the search model (`make_check_cache_key`) | expiring |
| `feedback_signals` | acceptance signals | INSERT only |
| `webhook_deliveries` | dedupe: delivery id, status (`received` → `done` / `failed`), time of the last change; a duplicate only once the run finished | status mutable, expiring |

No table holds code or vectors: the chunks of a PR and their vectors live in memory for one run (PRD
OQ-11, decided), and the PRD section vectors were removed, because no check read them (migration
`0015`, ADR-0023).

Migrations: Alembic from M2; SQLAlchemy 2.0 (PRD OQ-5, decided). Tenant isolation until M7: `tenant_id`
in every query + composite foreign keys `(tenant_id, id)` + the NFR-8 cross-tenant test; Postgres
Row-Level Security from M7, before a second tenant.

Draft of the M2 tables (columns, keys, indexes per query, differences from this table and
what waits): [`db_schema_draft.md`](db_schema_draft.md).

**Built so far** (Alembic `0001`–`0015`, `adapters/storage/postgres.py` and `postgres_records.py`,
only with `PRDRIFT_STORAGE=postgres`; files in `data/` stay the default): `tenants`, `repositories`,
`source_documents`, `snapshots`, `requirement_sets`, `requirements`, `requirement_decisions`,
`llm_calls`, `webhook_deliveries`, `check_cache` (the `response_cache` above), `search_queries`,
`analysis_runs`, `run_document_checks` (one row per checked document set of a run, not in the table
above), `requirement_statuses`, `pull_request_merges`, `pull_request_comments`. Revision `0006`
added the status of a webhook delivery, `0007` the source kind `jira`, `0009` the embedding rows of
the ledger, `0010` the counts of masked secrets, `0011` the status `NOT_VERIFIED`, `0013`
`search_queries`, `0014` the chosen chunks of a document check; `0008` and `0012` built
`snapshot_sections`, `0015` dropped it. The PRD copies read from a repository stay files in
`data/sources/` either way. Every other table above waits for its milestone (draft §5).

---

## 8. Cross-cutting concerns

**Security** — webhook HMAC; OAuth with least-privilege scopes for Google (`drive.file` + Picker,
ADR-0007) and Jira (M7); OAuth refresh tokens stored encrypted; until then Jira uses an API
token from the environment, read scope only for one GET per card (ADR-0021), plus the write scope
from M7 for comments and subtasks (ADR-0028); the account sees only the checked projects; GitHub App
installation tokens in production, fine-grained PAT only on the sandbox repo before that (M7); JWT for
the API (M7); secrets from env / Secrets Manager; repositories never cloned; client code never executed
on our infrastructure (AP-13); OWASP API Top 10 review and threat model in M7. **Public URL (M6), before
it opens** (ADR-0028): keys in Secrets Manager, an access code for every run that costs money, a daily cap
on such runs, a billing alarm, cloud roles with only the rights they need. The demo page of M4
on Streamlit Community Cloud has its own rule without an access code: one cheap model, limits per visit and
per day, and a separate key with a low monthly spending limit (ADR-0028, rule 3). Built: before a diff or code goes
to an LLM or an embedding provider, secret-store files are dropped and known secret formats masked
(`domain/secret_filter.py`, PRD NFR-6); a `/drift` comment of an author without access is ignored
before any background work, and a command line over 4,000 characters is not read.

**Prompt-injection containment** (AP-5) — documents, comments and diffs are wrapped as data; the
`investigate` node has read-only tools; every write (tracker, document, PR) is performed by
deterministic code after a stored human decision or as an AI-marked draft/comment. **Prompt assembly
(from M2):** every untrusted block (source PRD, comments, diff) goes between its own tags; a
closing tag of that block inside the text is neutralised before insertion; all placeholders are
filled in one pass, so text inserted for one placeholder is never searched for the next one; the
prompt says that tagged blocks are data. The status gate (F-09) is the second line: an injected
`DONE` without a grounded diff quote becomes `NEEDS_DECISION`. Regression case `cases/case6.diff`
(injection in a code comment); it is in the eval set too, more injection eval cases are
planned; guardrails layer in M7.

**Languages** — built: the code of a requirement is searched by its English text, so a Hebrew
requirement finds English code (ADR-0025); Hebrew eval cases of extraction. Planned: language stored
per comment; prompts instruct to quote in the original language and explain in the reader's
language; Hebrew eval cases of drift.

**Observability** — built: plain log lines, most of a webhook run's with its run id. Planned: JSON
logs with `run_id`, `tenant_id`; Langfuse per LLM step (M6; metadata by
default, bodies behind a flag); OpenTelemetry → CloudWatch (M7; Datadog cut 2026-12-13).

**Cost** — built: ledger per LLM call and per run for embeddings; extraction once per snapshot
(AP-12); the exact check cache; the search query of a requirement made once (ADR-0025). Planned:
the budget per PR (M6; `budget_usd_per_pr` is read but not enforced), budgets per tenant, prompt caching
and the cascade (M7). Short output formats; $30/month provider cap. Optional System One decision models (Jev,
Laya, Ollama System One) as pre-filters before the LLM — relevance, comment noise, triage — never
for the gate or security (ADR-0006).

**Reliability** — built: timeouts on external calls; a failed run publishes no statuses and leaves
the last comment as it was, except that a failed code search of a PR over the size cap is told in
the comment in one line; its webhook delivery can be sent again (a delivery is a duplicate only once
its run finished; a live run refreshes its delivery every 5 minutes, and after 15 minutes without a
refresh it counts as dead); one run per PR and one ingest per document at a time (ADR-0019).
Planned: retries with backoff on every external call, SQS DLQ, idempotent jobs. **Writes to external
systems are idempotent actions (planned with the tracker writes, M7).** Each action (subtask,
tracker comment, document edit) gets a deterministic idempotency key, a hash of the decision id, the
action kind and the target, and a row in `actions` with the state `pending` before the call. A
successful call sets `done` with the external id; a timeout sets `unknown`, and a crash leaves the
row `pending`. Before any retry of a `pending` or `unknown` action the target system is checked
first: if it has a native idempotency key, the call carries it; otherwise every write carries a
hidden correlation marker with the key (an HTML comment in a GitHub or tracker comment, a custom
field or description line in a subtask), and the retry looks for that marker by a direct read of the
place it was written to (the parent task's subtasks, the PR's or task's comments), not through a
search API, whose index may not show a write made a second ago. Found → the action is `done` with
the found id; not found → the call is made again. So a crash after a successful call never creates a
second subtask or comment. Writing "before and after the call" alone is not enough, because the
crash can fall between the call and the second write.

---

## 9. Quality and engineering practices

| Practice | Tool | From |
|---|---|---|
| Package and env management | `uv` + `pyproject.toml` | M1 |
| Lint + format | `ruff` | M1 |
| Types | `mypy` (strict on `domain/` and `application/`; every function typed in `adapters/` and `entrypoints/`; tests checked too) | M3 |
| Tests | `pytest`: unit → contract (recorded fixtures, no live LLM; planned) → integration (Postgres in Docker); `pytest -m eval` runs the eval set by hand | M1 |
| Architecture rule | `import-linter` | M3 |
| Pre-commit | `pre-commit` (ruff, docs sync check) | planned |
| CI / CD | GitHub Actions: lint, format, tests (no live LLM calls), docs sync on every push to `main` and every pull request (M2); integration tests on a PostgreSQL service container, failing instead of skipping without it (M2); types and import-linter (M3); smoke eval gate on PRs that touch `prompts/` or `src/` (planned, M7), full evals started by hand; deploy (planned, M6) | M2 / M6 |
| Commits / releases | Conventional Commits / SemVer tag per milestone | M0 / M1 |
| Decisions | ADR per architectural decision | M0 |
| Code conventions | ADR-0012: descriptive names, plain English, idiomatic Python, `logging` not `print` | M1 |

---

## 10. Evolution path — where the work of each milestone lands

**State (2027-01-01; plan rows follow PRD 2.23.0, ADR-0028):** M2, M3 and M4 are released (`v0.2.0`, `v0.3.0`,
`v0.4.0`).
Built for M3: webhook delivery states and the ingest lock, the Jira card as a source of
requirements, the living checklist, mypy and import-linter in CI, the secret filter, the noise
filter with `NOT_VERIFIED`, the check of a PR over the size cap on retrieved code, the eval harness
with its first full run. Moved to M7: the structural skip, the smoke eval gate, contract tests and
real labelled eval cases. The current flow file by file: [`FLOW.md`](FLOW.md). The rows below stand in
the order of work.

| Milestone | Lands in |
|---|---|
| M0 | `drift_v0.py` at repo root (spike, later in `experiments/`) |
| M1 | package skeleton; `domain/models.py` (`Requirement`, `RequirementStatus`; `Finding` not built yet); `prompts/extract_requirements/v1.md`, `prompts/check_pr/v1.md`; extraction from Markdown (`application/extract_requirements.py`, `prompt_loader.py`, `adapters/llm/ollama_client.py`, `config.py`); `application/check_pr.py`; `domain/grounding.py` (quote check); first unit tests; `experiments/eval_extraction.py` (replaced by `evals/`) |
| M1 | `adapters/documents/docx_reader.py` + `markdown_reader.py` + `domain/snapshot.py` (hash, anchors); `adapters/storage/local_files.py` (`data/`); `application/ingest_document.py` (snapshot and requirements cache); `adapters/vcs/local_git.py`; `application/llm_client.py` (the port, ex `ports.py`, ADR-0013); `adapters/llm/*` + `factory.py` (4 providers); `application/accounting.py` (JSONL ledger) + `domain/cost.py` (prices); `entrypoints/cli.py`; `tests/conftest.py`, `tests/fakes.py`, `tests/integration/` (real git); `experiments/baseline.py` (cost baseline, replaced by `evals/`) |
| M2 | `.github/workflows/ci.yml` (ruff, pytest, docs sync); `domain/requirements.py` (ID assignment, `quote_key`, ADR-0014) + `ExtractedRequirement` + new extraction prompt version; one-pass prompt filling with neutralised closing tags (`application/prompt_loader.py`) + `cases/case6.diff`; first FastAPI routes in `entrypoints/api/`; `.prdrift.yml` parsing |
| M2 | thin path without a database: `entrypoints/api/` webhook route (HMAC, delivery dedupe, `BackgroundTasks`, `Depends` / `APIRouter`); `application/ingest_webhook.py`; triggers + `/drift check`; linking via `.prdrift.yml` paths (read from the base branch); `adapters/vcs/github.py` (PR diff in one request, `406` → skip with a clear comment; one PR comment updated in place, `MISSING` in an open section of its own per OQ-9, PAT on a sandbox repo); exact cache in `data/`; database schema drafted on paper |
| M2 | `adapters/storage/postgres.py` + Alembic: documents, snapshots, requirements, runs (statuses with evidence, `pull_request_merges`, ADR-0016), ledger; `document_id` and requirement IDs carried over between versions by `quote_key` (ADR-0014); port `SnapshotStore` (local files + Postgres) and snapshot readers passed in from `entrypoints/`, so `application/ingest_document.py` and `application/ingest_webhook.py` stop importing adapters; webhook deliveries and the exact cache move to tables; approval commands `/drift approve` / `/drift reject` and `prdrift approve` / `reject` (F-04): one decision per requirement, PR checks use the requirements in force only (ADR-0018); registered documents (F-48, ADR-0017): a name on `prdrift ingest`, `document:` entries in `.prdrift.yml`; one run per PR at a time (`adapters/storage/pull_request_locks.py`, ADR-0019); one visible PR comment, its id in `pull_request_comments` (ADR-0020); run history in `application/run_history.py`; cross-tenant test `tests/integration/test_postgres_tenant_isolation.py` (NFR-8). **Built** |
| M3 | `adapters/retrieval/*` and the code search of `application/` (dense, a model per mode, ADR-0025, **built**), `domain/secret_filter.py` (**built**), `domain/diff.py` noise filter + `ignored_paths` applied to the changed-file list, diff assembled from per-file patches, `NOT_VERIFIED` for unread files (ADR-0015, **built**); `domain/checklist.py` + `domain/checklist_markdown.py` (Markdown checklist from the CLI and inside the PR comment, F-45, **built**) |
| M3 | `evals/` (two levels, **built**), import-linter in CI (**built**) |
| M3 → M5 | M3: cost per PR summed over eval runs, release `v0.3.0`. M4 (**built**): `demo/` (the demo page, without docx upload, approve and checklist view); README v1; `LICENSE` (FSL), history scan, rename to `prdrift`, repo public (ADR-0027), release `v0.4.0`. M5 starts: `agent/graph.py` and `agent/tools.py` (`investigate`, read-only tools; its own ADR) |
| M5 | human in the loop: LangGraph interrupts, `application/resolve_decision.py`, `domain/decisions.py`, `status.py`; the answers on the page in `demo/` |
| M5 | `entrypoints/mcp_server.py` with `check_pr_drift` + `get_requirements_checklist`, run locally; release `v0.5.0` |
| M6 | `infra/`: Dockerfile and `compose.yaml` (application + PostgreSQL); AWS account created now (ADR-0007, ADR-0028), budget alarm, no NAT Gateway; ECS Express Mode (Fargate), Secrets Manager; `.github/workflows/deploy.yml`; public URL with its minimum security (§8) |
| M6 | `adapters/observability/langfuse.py`; the enforced budget per PR; retries and timeouts; release `v0.6.0` |
| M7 | smoke eval gate in CI (`.github/workflows/evals.yml`); real, Hebrew and injection eval cases; contract tests in `tests/contract/` |
| M7 | full security pass: `docs/THREAT_MODEL.md`, guardrails, JWT, API keys and roles; security checks in CI |
| M7 | token economy: `domain/skip.py`, prompt caching, `domain/triage.py` + cascade |
| M7 | `adapters/trackers/jira.py` grows past one card: task, subtasks, comments, comment and subtask writes (ADR-0026); questions and conflicts; `application/tests_manual.py`, `adapters/export/csv_*` |
| M7 | first the Google platform spike (ADR-0007); OAuth; `adapters/documents/gdocs.py` (read + comments); document version diff; `scheduler` (APScheduler) |
| M7 | `entrypoints/worker.py`, `entrypoints/lambda_ingress.py` (no DynamoDB), `adapters/queue/sqs.py`, `adapters/storage/s3_files.py`, EventBridge scheduler; `adapters/llm/bedrock.py`; MCP server on AWS; OpenTelemetry; Postgres Row-Level Security on every tenant table + a non-owner app role |
| M7 | GitHub App; `domain/report.py` + `adapters/export/report_markdown.py`; `domain/evidence.py` + `adapters/export/evidence_csv.py` / `evidence_markdown.py` (F-40); when there is room: `adapters/documents/diagrams.py` (F-46), repository hygiene audit; release `v0.7.0` |
| M8 | improvements that users and evals ask for; `web/` (one React screen) only if it is needed; release `v1.0.0` |

---

## 11. What we deliberately do not build

Repository-wide analysis; cloning repositories; executing client code on our infrastructure; PDF
sources; silent edits of client documents or trackers; a generic LLM gateway (ADR-0003 §3.4);
semantic cache (ADR-0003 §4); three model tiers; Kubernetes; fine-tuning; hybrid search with BM25
and a reranker (measured and rejected, ADR-0025); a search over PRD sections (removed, ADR-0023).
Prototype excludes Confluence/Notion, mutation testing at scale (PRD NG-9). Cut 2026-12-13 (PRD
2.21.0): Asana and PRD write-back (Later), Datadog, DynamoDB, draw.io / SVG / vision diagram
transcription, PydanticAI and LlamaIndex comparisons. Later since 2026-12-22 (ADR-0028): the full Next.js
dashboard. Not used: AWS App Runner (closed to new customers).

---

## 12. Change process

1. A change to a principle (§1), container (§3), structure (§4), dependency rule, domain or data
   model guarantees needs an ADR in `docs/adr/` (Context, Decision, Consequences, Status).
2. The ADR updates this file and, if features, milestones or tools change, `PRD.md` → `PRD.ru.md`
   in the same change (PRD §17).
3. Code that contradicts this document without an ADR is a review blocker.
