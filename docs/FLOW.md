# PRDrift — current flow (as built)

What the code does today, file by file. `ARCHITECTURE.md` is the target; this file is the present.
Update it in the same change whenever a file in `src/`, `prompts/`, `experiments/` or `scripts/` is
added, removed, renamed or rewired.

Diagram rules (some Markdown viewers render all diagrams of a file on one page and silently drop
one when they clash or grow too complex): node ids carry a per-diagram prefix (`a_`, `b_`, `c_`, `d_`,
`e_`, `g_`, `h_`, `l_`, `t_`, `v_`, `x_`); only plain boxes `[...]` and rounded boxes `([...])`, no diamonds, subgraphs or cylinders.

**State:** 2026-12-12 (latest): `code_retrieval.py --voyage-tier free|tier-1` sets the Voyage account limits (`VoyageLimits` in `retrieval_models.py`: pause between requests, estimated tokens a request); one pacer per tier is shared by both roles, both models and the reranker. Earlier the same day: chunk vectors of local models can be made on a Colab GPU: `experiments/colab_vectors.py export` writes the distinct chunk texts of a pairs file (held-out code only) and the cached model revisions to `data/colab/`, `experiments/colab_embed_chunks.py` embeds them on Colab with the same settings and saves every 100 texts, and `colab_vectors.py import` files the vectors under a cache key of their own (`... imported from {label}`); `code_retrieval.py --imported-chunk-vectors {label}` reads chunks only from that key (a missing chunk is refused, never embedded on this CPU) and embeds queries here. Earlier the same day: the miss-cost judge `experiments/miss_cost.py` runs on held-out pairs files (`--pairs`): `chunk_item_codebases()` cuts each pair's own codebase through `experiments/codebase_pool.py` (the one way to cut code, shared with `code_retrieval.py`), top-up chunks come from other files of that codebase, and the `also_contains` chunks of a part are never shown as neighbours, so a miss stays a miss; the dev-pairs inputs are unchanged. 2026-12-11: two cloud rerankers for the retrieval screen in `experiments/retrieval_models.py`: `VoyageReranker` (`voyage:rerank-3`, the free-tier Voyage model, batches cut so the query counted once per document fits the request budget, the same pacer as the Voyage embedders, waits left out of the saved seconds) and `CloudflareReranker` (`cloudflare:@cf/baai/bge-reranker-base`, all documents of a query in one request, Cloudflare cuts a pair over 512 tokens); a row reranked by either says the code leaves the machine, and `--local-only` refuses them. Earlier the same day, held-out set (b): `experiments/data/heldout_b_slova_pairs.json`, a Hebrew-first human PRD for the owner's slova project; its code is a frozen copy (git-ignored `data/heldout_b/`, SHA-256 per file in the pairs file) that `experiments/codebase_pool.py` cuts as it is (HTML into windows); a single pair may name a window by a line it contains, and a part may list alternative chunks (`also_contains`: a function split between two overlapping windows is found in either). Earlier the same day, held-out set (a) of the retrieval gate: `experiments/swe_bench_tasks.py` picks 25 SWE-bench Verified tasks by a seeded rule and finds the chunks their gold patch changes; `experiments/data/heldout_a_swe_bench_pairs.json` holds the frozen pairs, each naming its repository and commit; `experiments/codebase_pool.py` clones a repository once (git-ignored `data/heldout_repos/`) and cuts its package at a commit; `experiments/code_retrieval.py --pairs` searches each held-out item only in its own codebase (BM25 word weights per codebase). 2026-12-10: retrieval gate experiments (PRD F-10): `experiments/miss_cost.py` measures what a retrieval miss costs in false MISSING statuses and gives the recall threshold r_min; `experiments/code_retrieval.py` scores retrieval setups (model x chunk format x search method) on the same pairs, with vectors cached per model, revision and kind of text; `experiments/retrieval_search.py` holds BM25, Reciprocal Rank Fusion, two-step search and the place scores; query variants come from `experiments/query_rewrite.py` (prompt `rewrite_query/v1`), Voyage models, the Qwen3 query task line and two local rerankers from `experiments/retrieval_models.py`; the saved rewrites, reranker scores and miss-cost answers go through `experiments/json_lines.py`, which skips a line cut by a stopped run (also one cut inside a multi-byte letter) instead of failing. Nothing in `src/` changed. 2026-12-09: the secret filter is wired into both ways out (PRD NFR-6). `filter_diff()` drops the file sections of secret stores (by the new or the previous name, `is_secret_store_change()`) and masks the rest; `check_pr()` filters every diff before the prompt (the CLI and the HTTP check too), and the webhook filters once per run right after linking and the size limit (the raw diff is measured first, so the regular expressions never read more than the limit), so the exact-cache key, the check and the comment use only the filtered diff. The JWT rule starts after a `-` only when that `-` is not inside a word, so a hostile line of `-eyJ` is read once, not once per start. A PR of only secret stores gets a problem comment and no LLM call (`OnlySecretStoresError`). The comment says how many secrets were masked and names the skipped files; `RunProgress.note_secret_filter()` puts the counts per kind into `RunRecord.masked_secret_counts`, stored in `analysis_runs.masked_secret_counts` (migration `0010`). `chunk_pull_request()` never reads a secret-store file and masks each head file before the cut, so no chunk sent to the embedder holds a secret. Earlier the same day: `domain/secret_filter.py` added with `is_secret_store_path()` and `mask_secrets()` (known secret formats → `[REDACTED:{kind}]`, line numbers kept, counts per kind). 2026-12-08: `check_pr` uses prompt `v4` by default: `v3` with examples from other areas than the test cases (the `v3` example repeated `REQ-002` of the baseline, so its numbers were not fair; `tests/unit/test_prompt_loader.py` now fails when the default prompt quotes a baseline requirement) and the rule "a requirement that limits another one does not break it"; comparison in `experiments/results/check_pr_v4_vs_v2_20261208T152859Z.md`. Earlier the same day: `check_pr` used prompt `v3` by default (`PROMPT_VERSION`): the model is offered four statuses only (no `NOT_IN_THIS_PR`, ADR-0024) and the rule "a check never written is `MISSING`, a value written wrong is `CONTRADICTED`"; `v2` stays for comparison (`baseline.py --prompt-version v2`). The baseline has `case7` (assignment in the condition, a `SyntaxError`) and `case8` (off by one), so it checks 8 cases; the v2/v3 comparison is in `experiments/results/check_pr_v2_vs_v3_20261208T134133Z.md`. Earlier the same day: a model answer `NOT_IN_THIS_PR` becomes `MISSING` (ADR-0024): `domain/status_rules.py` `replace_model_not_in_this_pr()` runs at the end of `apply_status_gate()` and on every check-cache hit (a defence: the cache key holds the check prompt version, so entries saved with v2 are no longer found); `case5` is labelled `MISSING`; `experiments/baseline.py --prompt-version` picks the prompt file (path from `prompt_loader.get_prompt_path()`), the report names it, and its new column "Model NOT_IN_THIS_PR" counts these mappings apart from "Gate changes" (statuses the model could not prove); the gate log line counts them too. 2026-12-07: the embedder is chosen by `PRDRIFT_EMBEDDER`, and a run's embeddings have a ledger entry, not wired into a flow yet (ADR-0023, F-10). `config.read_embedder_kind()` reads `local` (default) or `cloudflare`; `adapters/retrieval/factory.py` `make_embedder()` builds `SentenceTransformersEmbedder` or `CloudflareEmbedder` and never falls back to the other one; `check_embedder_settings()` runs at server start (`app.py` lifespan), so an unknown value or `cloudflare` without `PRDRIFT_CLOUDFLARE_API_TOKEN` and `PRDRIFT_CLOUDFLARE_ACCOUNT_ID` stops the server with one line. Every embedder has a `provider` (`local`, `cloudflare`) and `embed_and_count()` → `EmbeddedTexts` (vectors + `EmbeddingUsage`: distinct texts sent, input tokens, a note when the tokens are estimated); `CloudflareEmbedder` reads the tokens from `result.meta` (`cost_metric_value_1`) and, when an answer has none, counts one token per character and says so. `application/accounting.py` `AccountedEmbedder` wraps the embedder of one run, counts every `embed()` (texts, tokens, time, sha256 of the texts, the first error) and `write_ledger_entry()` adds one entry per run: `call_kind` `embedding`, `text_count`, `token_count_note`, cost from `domain/cost.py` `compute_embedding_cost_usd()` (0.0 for `local`, none on Cloudflare's free plan); nothing embedded, no entry. `LedgerEntry` lines from before read as `llm`; the table `llm_calls` gets the three columns (revision `0009`, CHECK `call_kind IN ('llm', 'embedding')`). `sum_by_model()` groups by (call kind, provider, model), so `prdrift ledger` prints embedding lines apart, starting with `embeddings |`, and `prdrift check` prints a run's embeddings on a line of their own (`format_embedding_summary()`, "tokens not counted" for the local model, "(estimated)" for an estimate). The PR comment footer keeps the LLM cost next to the LLM's provider and model (`compute_run_cost()` of the `llm` entries only, so a free provider is never shown as $0.0000) and adds the embeddings after it (`summarize_embedding_cost()` → `domain/cost.py` `EmbeddingCost`, `format_embedding_cost()`); the stored run's cost counts every entry; `RunProgress.llm_entries` is now `ledger_entries`; `made_llm_call` and the API's tokens count LLM entries only. `Embedder.close()` (no-op by default; Cloudflare closes its HTTP client) lets the caller of `make_embedder()` close any embedder through the port. `section_index.py` `search_sections()` embeds a question and searches only the vectors of the embedder's own model and revision; after a switch of the embedder the old vectors are not used, the answer is empty and a WARNING says to embed the sections again. `experiments/embedding_models.py` measures `cloudflare:@cf/baai/bge-m3` too (no download, no PyTorch); a `real_cloud` test sends one real request, only by hand. Earlier on 2026-12-07: the code of a PR as chunks, not wired into a flow yet (F-10, OQ-11). `domain/diff.py` `parse_unified_diff()` reads a git-style diff into `ChangedFile` items (path at the head, `previous_path` of a rename, `added` / `modified` / `deleted` / `renamed`, binary, `changed_line_ranges` of the head version: added lines, and the lines on both sides of a gap where lines were only removed; quoted, octal-escaped paths decoded); `find_changed_line_ranges()` also takes a per-file patch. `application/pull_request_chunks.py` `chunk_pull_request()` reads only the changed files it is given at the head commit through a `HeadFileReader` (a deleted, binary, missing, unusable or NUL-holding file gives no chunks and is logged), cuts them with the `CodeChunker` and marks the chunks that hold a changed line (`mark_changed_chunks()` → `PullRequestChunk`); `embed_pull_request_chunks()` embeds every distinct text once, 32 texts per `embed()` call, each batch through `check_vectors()`, into a `PullRequestCodeIndex` in memory (changed chunks first, so they win ties of `rank_by_similarity()`; `find_nearest()` → `FoundChunk` with its similarity). Nothing of the code is stored. The noise filter is not built yet: the caller passes the files to cut. `experiments/pull_request_chunk_timing.py` times the embedding on commit ranges, local and Cloudflare on the same chunks. 2026-12-06: a second embedder, not wired into any flow yet (ADR-0023, F-10). `adapters/retrieval/cloudflare_embedder.py` `CloudflareEmbedder` sends texts to `@cf/baai/bge-m3` on Cloudflare Workers AI (httpx, `POST .../accounts/{id}/ai/run/@cf/baai/bge-m3`, Bearer token from a `SecretStr`, account id checked as 32 hex characters before it enters the URL): every distinct non-blank text once, lone surrogates sent as `?` (`make_sendable()`), at most 100 texts and 50,000 characters per request (`split_into_batches()`: the 60,000-token window counts the whole request, a real 100-chunk request got 413), `truncate_inputs: false` (a text that is too long is an error, never cut); a blank text gets a zero vector without a request; the answer's `result.data` passes `check_vectors()` and is scaled to length 1. Its vectors are named `cloudflare:@cf/baai/bge-m3`, revision `cloudflare-2026-12`, so they never meet vectors of the local model. A refused token (401/403), the used-up daily free allowance (429, code 3036), another 429 or a 5xx, a timeout, no network, another refusal (with Cloudflare's reason on one line) and an answer without vectors raise `EmbeddingServiceError` (new in `application/embedder.py`), one line without the token. Earlier on 2026-12-06: source files can be cut into code chunks, not wired into any flow yet (F-10, ADR-0008). `adapters/retrieval/tree_sitter_chunker.py` `chunk_source_file(path, text)` picks the language by file suffix (`detect_language_from_path()` of `tree-sitter-language-pack` 2.0), parses the file with the grammar from the local cache only (`load_cached_grammar()`, `Pack.language_cache_only()`; a missing grammar is one WARNING per language and per process), finds the definitions of the `DEFINITION_KINDS` table (Python, C#, Java, JavaScript, TypeScript, TSX, Go; a function inside a class is a method, a function is not searched inside) with an explicit stack, and gives each run of lines to the innermost definition around it (`group_lines_by_owner()`): a method is one chunk, the lines of its class outside the methods are chunks named by the class (`Invoice.Line.price`), code outside every definition is `top_level`; lines of only brackets make no chunk, no line is in two chunks. A chunk starts at its decorators, `export`, `const ... =` or Go `type` when it is the only thing in them (`WRAPPER_TYPES`), and at the comments right above it that start their line. A file in a language without a grammar or a table row, or with a syntax error, is cut into windows of 60 lines with 10 lines of overlap (`domain/code_chunks.py` `split_into_line_windows()`); every chunk is cut at line borders to at most 4000 characters (`split_long_chunks()`, a longer single line inside the line), each piece keeping its name. Windows line ends become plain ones, line numbers count from 1 as in a diff. `application/code_chunker.py` holds the port, `CodeChunker` = a function (path, text) → chunks. The grammars are downloaded once by `scripts/download_grammars.py` (`download_grammars()`; in CI before the tests). 2026-12-04: embedded PRD sections can be stored and searched, not wired into any flow yet (F-10). `application/section_index.py` holds the `SectionIndex` port; `PostgresSectionIndex` keeps the sections in the new table `snapshot_sections` (pgvector, migration `0008`), `InMemorySectionIndex` in memory. A search compares only vectors of one document version, one model and one model revision. Client code has no table: its text and vectors live in memory for one run (OQ-11). The embedder now reports `model_revision` and checks what the model returns. 2026-12-02: `experiments/embedding_models.py` compares three multilingual embedding models through that adapter on `experiments/data/embedding_pairs.json` (32 requirement lines written in Hebrew first, translated into English and Russian, each with a near-miss distractor in all three languages). Earlier the same day: an `Embedder` port and a local embedding adapter exist, not wired into any flow yet (groundwork for retrieval, F-10). `application/embedder.py` holds the port and two pure functions, `cosine_similarity()` and `rank_by_similarity()` (unit rows once, then dot products; a zero vector gives 0.0, never NaN; different sizes raise `VectorSizeError`); `adapters/retrieval/sentence_transformers_embedder.py` runs `PRDRIFT_EMBEDDING_MODEL` on the CPU, loads it on the first text, embeds every distinct text once, gives a blank text a zero vector and adds the E5 `query: ` / `passage: ` prefix itself. sentence-transformers and CPU PyTorch are the optional `embeddings` group; without it the first embed raises `EmbeddingsNotInstalledError` with the install command. 2026-11-30: the PR comment shows the living checklist of every checked document with an approved list (F-45, part 3, ADR-0010 point 4). `build_checks_comment()` calls `build_checklist_sections()` after the checks: with a run history (Postgres) and a document that keeps decisions (`DocumentRequirements.document_key`, set by `choose_requirements_for_check()`, which now takes a `DocumentKey`), `living_checklist.py` `build_run_checklist()` reads `RunHistory.load_latest_statuses()` and adds this run's gated statuses from memory as `JudgedStatus` items (this PR, not merged, finish time now), because the run is stored only after its comment is published; a document named twice gets one section, a document without an approved list none, and file storage none. `domain/checklist_markdown.py` (moved from `adapters/export/`, which is gone, so the domain comment can use it) renders the section with `render_checklist_details()` (a `<details>` with the summary "Requirements checklist ({name} v{N})", counts and table, no `##` heading) and `render_checklist_cut_note()` ("... left out: the comment is too long. Full checklist: `prdrift checklist {name}`"; no command for a `prd:` file, which the CLI cannot open). `render_pull_request_comment()` puts the `ChecklistSection`s after the document sections between `CHECKLIST_START_MARKER` and `CHECKLIST_END_MARKER` (HTML comments); when the comment with them is over the limit (`is_within_comment_limit()`), every section is replaced by its cut note before `cut_to_comment_limit()` cuts anything else, and when even the notes do not fit they are left out, so a cut never splits a marker (half a `<!--` would hide the footer). A checklist read that raises is a WARNING and the comment goes without that section: the check is paid already. `make_result_fingerprint()` drops the text between the markers, so a change made only by another PR updates the comment in place (ADR-0020). Earlier on 2026-11-29: `prdrift checklist {name}` prints the living requirements checklist of a registered document as Markdown (F-45, part 2; Postgres only, like `approve`). `--out {file}` writes it as UTF-8 with `\n` line ends, `--version N` (ASCII digits from 1) builds an older version. `application/living_checklist.py` `load_checklist()` loads the version through `SnapshotStore.load_document_review()` or, for an older one, `load_document_version()` (the last set of that version and the decisions made on sets up to it), takes `RequirementReview.checked` as the approved list (a version is approved when a person decided on at least one of its requirements; all rejected = an empty list), reads `RunHistory.load_latest_statuses(tenant, document, up_to_version)` and calls `build_checklist()`. `PostgresRunHistory.load_latest_statuses()` is one SELECT: `row_number()` over (`req_id`, decisive or not) ordered by finish time and run id, so per requirement id it returns the latest `DONE`/`CONTRADICTED` and the latest other status of the published runs of every PR on versions up to N, open PRs too; a LEFT JOIN of `pull_request_merges` (tenant, repository, PR number) sets `JudgedStatus.is_merged`, and the Source cell says "PR #N (not merged)" for an open or abandoned PR (ADR-0016 counts only merged ones); the query is built by `make_latest_statuses_query()`, every joined table is filtered by `tenant_id`, the document by `make_document_id_query()` as a subquery. An unknown document, a version it does not have, or a version asked for by number that was never approved is one line and exit code 1 (`ChecklistError`); the newest version without decisions prints "No approved requirements for {name}." with exit code 0. Earlier on 2026-11-29: the living requirements checklist exists as code (F-45, ADR-0010). `domain/checklist.py` `build_checklist()` is a pure function: from the approved requirements of one document version and `JudgedStatus` items (a status with its PR number, run id and finish time) it builds a `Checklist` of `ChecklistItem`s sorted by requirement number (REQ-1000 after REQ-999); the status shown follows the feature state (ADR-0016): a `DONE` or `CONTRADICTED` beats any other status, also a newer one, and inside each group the newest finish time wins, the higher run id on a tie; a version without a list or a list without a version is a `ValueError`; a requirement no run judged is `NOT CHECKED`, a status of a requirement outside the approved version is dropped, quotes and evidence are cut to 120 characters with "...". `adapters/export/checklist_markdown.py` `render_checklist_markdown()` writes a header (document, version, counts per status) and one table, escaped with `make_table_cell()`; no approved list gives one line, an empty list a header and a note. 2026-11-28: fixes of the DRIFT-40 review. A live webhook run keeps its delivery fresh: `webhooks.py` `keep_delivery_fresh()` runs a daemon thread that calls `DeliveryLog.refresh_delivery()` every `DELIVERY_HEARTBEAT` (5 minutes, `delivery_status.py`) until the run ends, so a run that waits up to 30 minutes for a lock is not taken for dead after `STALE_DELIVERY_AFTER` (15 minutes); a failed refresh is a WARNING. `refresh_delivery()` touches only a `received` row or line. The Postgres claim checks the tenant too, and `finish_delivery()` logs a WARNING when no row was marked. A file delivery log that cannot be read or written raises `StorageWriteError` on the claim, and the route answers 503 "storage is not available" as for a stopped database; a file line whose time has no zone counts as broken. Inside the document lock an ingest also holds `SourceLockKey` (tenant + sha256 of the source bytes, `make_lock_text()` = `source:...`), in `ingest_document()` and `ingest_snapshot()`, so the same bytes under two documents (a `prd:` file and a registered name, one file in two repositories) are extracted once; the order is PR → document → source. `PostgresSnapshotStore.save_ingest_result()` retries only a conflict on `PARALLEL_SAVE_CONSTRAINTS` (the extraction key and the version number) and raises any other `IntegrityError` at once. Earlier on 2026-11-28: a PR finds its Jira card (F-06, part 2 of the Jira card reading). `.prdrift.yml` may name a project (`jira: {project: DRIFT}`, `config.JiraLink`: capitals, digits and `_`, strict text); only then does `link_pull_request.py` `find_task_key()` read a key from the start of the PR's head branch (`CodeChange.head_ref`): `DRIFT-41` or `DRIFT-41-{slug}` link card DRIFT-41; another project, `DRIFT-41x`, a leading zero, lower case or a key later in the name link nothing (R-17), and without `jira:` Jira is never called. With a key the PR is checked against the card only, the `documents` entries are the fallback for a branch without a key; the entries whose paths the PR touches are named above the sections as not checked (`SKIPPED_DOCUMENTS_NOTE`, R-17). The key is found once per run. `build_checks_comment()` calls `load_linked_task()` (a `LinkedTask`: key + snapshot) before any LLM call (the card through the `TaskReader` the entry point gives: `dependencies.py` `get_tracker_task_reader()` = `jira.py` `read_jira_task()` bound to `config.read_optional_jira_settings()`, `None` when no `PRDRIFT_JIRA_*` is set; a partial login stops the server at start, `app.py` lifespan), then `ingest_task_document()` ingests it with `ingest_snapshot()` as `jira:{KEY}` without a repository, the same document as `prdrift ingest --jira`, and only its accepted requirements are checked. A card not found (`TaskNotFoundError`, 404 only), without "Done when", or a server without a Jira login give a problem comment and no LLM call; any other `TrackerError` (a rejected login, a timeout, Jira down) is an ERROR log and a `failed` run, so the PR keeps its last comment and the delivery can be sent again; only a decision command stored in that run is answered, with our own line (`JIRA_UNAVAILABLE_PROBLEM`) and never Jira's message. Text of the card that starts like a heading or a code fence gets a backslash (`escape_line_starts()`), and a code block gets a fence longer than any backtick run inside it (`choose_code_fence()`), so neither ends the "Done when" section; the key is checked with `fullmatch()`. No other document may be registered under a `jira:` name (`config.check_document_name()`). `/drift approve jira:{KEY}` and `/drift reject jira:{KEY}` work for the card of the PR's own branch only (`requirement_decisions.py` `find_document_to_decide()`); before the first read they say to run `/drift check`. The comment section of a card is headed "Jira card: {KEY}, version N" with the AI-extracted note (`render_section_heading()`). 2026-11-28 (part 1): a Jira card can be registered as a document (F-05, part 1 of the Jira card reading). `prdrift ingest --jira DRIFT-41` (Postgres only, no file and no `--name` with it, the key upper-cased and checked against `JIRA_ISSUE_KEY_PATTERN`) reads `summary` and `description` through `adapters/trackers/jira.py` `JiraClient.read_task()` (httpx, Basic auth from `config.read_jira_settings()`: `PRDRIFT_JIRA_BASE_URL` (https only, no login inside), `PRDRIFT_JIRA_EMAIL`, `PRDRIFT_JIRA_API_TOKEN` as a `SecretStr`; 20 s timeout; 401, 403, 404, 5xx, timeout, network error and a body that is not JSON become one `TrackerError` line without the token). `application/task_documents.py` `build_task_snapshot()` turns the ADF description into Markdown (`domain/task_text.py` `convert_adf_to_markdown()`: headings, paragraphs, nested bullet and numbered lists, bold, italic, strike, inline code, links, code blocks; an unknown or broken node gives its plain text) and keeps only the first "Done when" section (`find_done_when_sections()`: up to the next heading of the same level or higher, `#` lines in code blocks ignored; a second section is a WARNING); no section or an empty one raises `MissingDoneWhenError` before any LLM call. The snapshot has `source_kind` `jira` (revision `0007` adds it to both CHECK lists), `source_name` = the key and a `source_hash` of key + text; `ingest_snapshot()` runs it through the same steps as a file (`build_ingest_result()` now takes the source hash, the name and a function that makes the snapshot) under the name `jira:{KEY}`. `prdrift ingest` and `prdrift approve` say that such requirements are AI-extracted from task text. The Markdown anchors moved to `domain/snapshot.py` `build_markdown_anchors()`, shared by `markdown_reader.py` and the card. 2026-11-26: one ingest per document at a time. `ingest_document()` takes `ingest_lock` (the `PullRequestLock` port with a second key, `DocumentLockKey` = tenant + `DocumentKey`; both keys give `make_lock_text()` and `describe()`, and the adapters only use those) and runs every step from the stored-result lookups to `save_ingest_result()` under it (`build_ingest_result()`); a bad suffix fails before the wait. The webhook passes `WebhookStorage.pull_request_lock` (the PR lock stays held; a run holds one document at a time), `prdrift ingest` and `prdrift check` pass `make_pull_request_lock()`, so with Postgres two CLI commands with one document name wait for each other on one advisory lock; a server run never shares a key with the CLI, because a `prd:` file of a repository and a document registered by name are two documents (ADR-0017). A second ingest of the same version waits, then reuses the snapshot and the requirements (0 LLM calls, the same ids); different documents do not wait; a wait logs "document {name}: waiting for an earlier run to finish", and a wait over the limit raises `TimeoutError` in both lock versions (`PostgresPullRequestLock` turns Postgres's `LockNotAvailable` into it), which the CLI prints as one line with exit code 1. `PostgresSnapshotStore.save_ingest_result()` tries `save_ingest_rows()` once more after an `IntegrityError` (WARNING with the constraint name, `find_constraint_name()`): the second transaction finds the stored rows; a second conflict is raised. 2026-11-25: a webhook delivery is a duplicate only once its run has finished (revision `0006`). `webhook_deliveries` rows and the lines of `data/webhook_deliveries.jsonl` carry a status (`received` → `done` / `failed`, `adapters/storage/delivery_status.py`) and `updated_at`; rows and lines from before count as `done`. `DeliveryLog.remember_delivery()` claims a new id, a `failed` delivery and a `received` one older than `STALE_DELIVERY_AFTER` (15 minutes: its run died with the server); a `done` one and a fresh `received` one are `duplicate`. Postgres claims in one `INSERT ... ON CONFLICT DO UPDATE ... WHERE ... RETURNING`, so of two redeliveries at once exactly one runs; files read and rewrite under one `threading.Lock`. `process_pull_request_event()` returns the run's outcome, and `run_check_in_background()` calls `DeliveryLog.finish_delivery()`: `failed` for a `failed` outcome or a client that cannot be built, `done` otherwise; a failed mark is a WARNING and the row becomes claimable once stale. 2026-11-24: the webhook path ran against real GitHub with `PRDRIFT_STORAGE=postgres` (sandbox PR, Cloudflare provider; no code changed): a push, `/drift approve` and `/drift check` each wrote an `analysis_runs` row and updated the one visible comment, the repeated check came from `check_cache` with no LLM call, a resent delivery added no `webhook_deliveries` row and started no run, and a merged PR wrote `pull_request_merges`. A resent delivery of a comment that is not a command (PRDrift's own result comment) is answered `ignored`, not `duplicate`, because such comments are filtered before the delivery is stored. README and this file checked against the code. 2026-11-23: the history of PR checks in the database (draft §2.7–§2.9, §2.16, revision `0005`, ADR-0016). Every webhook run that reaches a check collects what it learns in a `RunProgress` (`application/run_history.py`: commits, diff hash and size, its ledger entries, one `DocumentCheckRecord` per checked document set) and, when it ends, writes one `RunRecord` through `WebhookStorage.run_history` (port `RunHistory`, only `PostgresRunHistory`; `None` with file storage, which keeps no history): one `analysis_runs` row (outcome `published`, `problem_comment`, `failed` with the exception class name, or `skipped` for a stale head; trigger, delivery id, versions, provider, model, `made_llm_call`, cost from the run's entries in memory = the sum of its `llm_calls` rows), and for a published run one `run_document_checks` row per document set (a PRD named in two `.prdrift.yml` entries counts once, `RunProgress.add_document_check()`; cache key, `from_cache`, undocumented behaviour) with a `requirement_statuses` row per requirement and the verbatim diff quote as evidence, all in one transaction; no raw diff anywhere (NFR-7). A status whose requirement is not in the checked set (an accepted requirement the newest extraction lost) is not stored (INFO log). An event that asks for no check writes nothing; a failed write is a WARNING. A `closed` delivery with `merged: true` writes `pull_request_merges` (`record_merge()` in the route, `INSERT ... ON CONFLICT DO NOTHING`, so a resent delivery adds nothing) and starts no check; closed without a merge or with file storage is ignored. 2026-11-22: one visible PR comment, stored by id (ADR-0020, draft §2.14, revision `0004`). Under the PR's lock the run loads the stored comment (`WebhookStorage.pull_request_comments`, port `PullRequestCommentStore`: `data/pull_request_comments/{host}_{id}_{n}.json` or the table `pull_request_comments`) and passes it with `make_result_fingerprint(body)` (sha256 of the body without run id and cost) to `publish_pull_request_comment()`: the same fingerprint is one `PATCH` by id with no comment list read; a changed one minimizes the old comment as outdated (GraphQL `minimizeComment`) and posts a new one at the bottom; a failed minimize falls back to the `PATCH` with a WARNING. The search for the newest own comment with the marker runs only without a stored comment or after a 404, and 3000 comments without the marker publish nothing (ERROR log). The run then stores the comment it published; a failed write is a WARNING. Earlier the same day: one run per PR at a time (ADR-0019, draft §2.13). A new reading that became ambiguous shows its reason ("Why ambiguous") under its line in "Waiting for the PM", as a new requirement does. `process_pull_request_event()` holds `WebhookStorage.pull_request_lock` (port `PullRequestLock` in `application/pull_request_lock.py`, key = tenant, GitHub repository id, PR number) around the whole run and the publishing: `InProcessPullRequestLock` (a `threading.Lock` per PR) for files, `PostgresPullRequestLock` (session-level `pg_advisory_lock` on a connection of its own from `get_lock_engine()`, an engine without a pool, so lock holders never take the stores' connections; released in `finally`, no transaction open while held, a 30-minute wait limit by `SET LOCAL lock_timeout`) for Postgres, both in `adapters/storage/pull_request_locks.py`, built once per process (`get_pull_request_lock()`). Both try the lock without waiting first and log "waiting for an earlier run" when the PR is busy. The PRD copy under `data/sources/` is created once and never replaced (`write_text_once()`: `rename()`, which Windows refuses over an existing file), so two PRs that link one PRD no longer fail on it; a failed `replace()` in `write_text_atomically()` removes its temporary file. A second delivery of the PR waits, then takes the check from the cache or checks the newer head. `build_comment_for_event()` returns a `PlannedComment` with the head it checked; before publishing, `DiffSource.get_pull_request_head_sha()` reads the head again, and a moved head publishes nothing (INFO log). Earlier on 2026-11-22: with `PRDRIFT_STORAGE=postgres` the last state of `data/` moves to tables (Alembic `0003`, draft §2.10–§2.12): the LLM ledger to `llm_calls`, the webhook delivery ids to `webhook_deliveries`, the exact check cache to `check_cache`; files stay the default, and the PRD copies stay files in both (D-10). Two new ports: `Ledger` (`application/accounting.py`: `JsonLinesLedger` and `PostgresLedger`; `ask_with_accounting()`, `check_pr()`, `extract_requirements()` and `ingest_document()` take `ledger=` instead of a path) and `CheckCache` (`application/check_cache.py`, with `make_check_cache_key()`, now a `CheckCacheKey` with the key parts; `FileCheckCache` and `PostgresCheckCache`). `WebhookStorage` holds `check_cache` and `ledger` instead of two cache functions and `data_dir`; `LocalFileStore` lost its two cache methods. A write that a paid run can live without raises `StorageWriteError` (`application/storage_errors.py`) in every adapter, and the run logs it and goes on. The webhook route records a delivery through `DeliveryLog` (`storage/factory.py`: `FileDeliveryLog` or `PostgresDeliveryLog`, one `INSERT ... ON CONFLICT (delivery_id) DO NOTHING RETURNING`, atomic across processes); the server deletes deliveries older than 30 days at start-up. `prdrift ledger` reads the totals through the port (the table adds up in one `GROUP BY`, median by `percentile_cont`); `prdrift import-ledger` copies `data/ledger.jsonl` into the table once, lazily, 500 lines per transaction, skipping lines already there. All Postgres stores share one engine per URL (`get_database_engine()`); each method opens and closes its own Session. A run's cost still comes from its `run_entries` in memory, never from `llm_calls`. 2026-11-21: a person decides on each extracted requirement (F-04, ADR-0018), and PR checks use the requirements in force of the newest version: a decision stays in force while its quote is in the PRD, so a new reading by the model or a dropped requirement stays checked with the accepted content and is only shown; only quotes with no decision wait. A decision (`accepted` or `not_a_requirement`) is stored per document, `quote_key` and content hash in `requirement_decisions` (Alembic `0002`, which drops the set approval columns of `0001`), INSERT only, the latest one counts. `domain/requirement_review.py` `review_requirements()` sorts the newest requirements into accepted, new, new readings and lost (accepted before, dropped by the new extraction while the PRD still has the quote); `checked` is what a check is sent. The comment shows each waiting one with its PRD sentence and flags, and commands with ids that really wait; `/drift reject` takes a reason (`requirement_decisions.reason`). `SnapshotStore.load_document_review()` gives the newest set and every decision; `save_requirement_decisions()` stores decisions. Commands: `prdrift approve {name} [--all]` asks per waiting requirement; `/drift approve {name} [REQ-...]` and `/drift reject {name} REQ-...` in a PR (same people as `/drift check`, a name from `.prdrift.yml`), then the check runs (`application/requirement_decisions.py`); a command that cannot be done is said above the check as "Nothing decided" and never replaces it, and a problem found after a stored decision still names it. Ids are carried over from the accepted requirements first (`choose_previous_requirements()`). File storage keeps no decisions (`keeps_approvals`): the check uses the newest list and says so. Tests pin `PRDRIFT_STORAGE=files` (`tests/conftest.py`). Earlier on 2026-11-20: a linked PRD or `.prdrift.yml` that exists but cannot be used (over 1 MB, not UTF-8, not a file) raises `UnusableFileError`, a `CodeHostError` subclass, and gives a problem comment; a broken GitHub answer and the setup and temporary errors stay log-only. Every `prd:` file is read and stored before any LLM call (`store_linked_documents()`), like the `document:` names, so a bad second file no longer comes after paid work on the first. Earlier on 2026-11-20: source documents are registered by name (F-48, ADR-0017). `prdrift ingest {file} --name {name}` stores the file as the next version of the document with that name in the tenant (Postgres only; without `--name` the name is the file name). A `documents` entry of `.prdrift.yml` has exactly one of `document:` (a registered name) and `prd:` (a repository file). The webhook loads every `document:` entry's last stored set by name before any LLM call (`SnapshotStore.load_registered_document()`, scoped by tenant; an unknown name gives a problem comment and no check) and reads no file for it; a `prd:` file becomes a document of its repository under its path (`DocumentKey` with a `RepositoryKey`, a `repositories` row by GitHub `repository.id`, the second partial unique index). `save_ingest_result()` takes the document and runs on every ingest, also when the snapshot and the requirements were reused from another document: a copy under a new name gets its own snapshot row and requirement set without an LLM call, so its next version carries the ids over. Only the document's latest version is reused: the bytes of an older version again (a reverted PRD) are a new version (`find_latest_snapshot_row()`). Later on 2026-11-20: Groq sends a smaller answer limit (6,000 tokens): its free tier counts the reserved answer against 8,000 tokens a minute and refused the 16,000 with 413; Groq's error body is shortened to one line; the cost baseline records a 413 for its case and goes on. Earlier on 2026-11-20: a fifth LLM provider, `cloudflare` (Cloudflare Workers AI through the
OpenAI-compatible adapter; token and account id from PRDrift's own `PRDRIFT_CLOUDFLARE_*`
variables in `.env`, the account id only in the URL, never in a message; free on the Workers Free
plan), now the default provider instead of `ollama` (Ollama Cloud is paid per token: its cloud models now have prices in `domain/cost.py`, only local Ollama models count as free), and server errors shortened to the
server's own text (`read_error_message()`). Tests hide the developer's provider keys and pin the
default provider (`tests/conftest.py`). 2026-11-19: the OpenAI-compatible adapter sends an explicit answer limit (16,000 tokens): Groq's default of 2048 cut the answers of the reasoning model gpt-oss-20b. 2026-11-19 (later): on Postgres a new version of a document keeps the requirement
ids of its previous version by `quote_key` and gives new requirements the next free number,
never a used one (`carry_over_requirement_ids()`, ADR-0014 point 4); `save_ingest_result()`
returns the stored requirements, and `ingest_document()` uses them, so the PR comment shows the
stored ids. The check cache key contains the requirement list. Files still number every
extraction from `REQ-001`. Earlier on 2026-11-19: snapshots and requirement sets go through the `SnapshotStore` port
(`application/snapshot_store.py`): `PRDRIFT_STORAGE=files` (default) keeps them in `data/` through
`LocalFileStore`, `PRDRIFT_STORAGE=postgres` in the six tables through `PostgresSnapshotStore`
(snapshot, set and requirements in one transaction; the document was named after the file, see
the latest entry). The entry points build the store and pass the snapshot
readers in, so `application/` imports nothing from `adapters/` (`test_architecture_rules.py`).
The API builds the store at startup (`lifespan`), so `postgres` without a database URL stops the
server; the CLI turns a database that is down or has no tables into one line and exit code 1.
`ingest_document()` stores the snapshot after the extraction, together with the new set. Webhook
deliveries, the exact cache, the PRD copies and the ledger stay in `data/`. 2026-11-15: the first
database tables exist as code: `adapters/storage/postgres.py` holds
the SQLAlchemy classes of `tenants`, `repositories`, `source_documents`, `snapshots`,
`requirement_sets` and `requirements` (draft §2.1–§2.6), and Alembic revision `0001` creates them
with the tenant `local` (`uv run --env-file .env alembic upgrade head`). `config.read_database_url()`
reads `PRDRIFT_DATABASE_URL` for Alembic only; no flow reads or writes the database yet, all state
is still in `data/`. CI runs the migration and every key and check of these tables on a PostgreSQL
service container (`tests/integration/`). 2026-11-14: a run's cost (PR comment footer, `prdrift check`, `POST /v1/checks`) is summed
from its ledger entries in memory: `ask_with_accounting()` adds every entry, failed calls included,
to the run's `run_entries` list before it writes the ledger file, so a lost ledger line no longer
lowers the cost or makes it unknown; `sum_run_entries()` is gone. The footer says
"cost n/a (free provider)" for a free provider, as the CLI does. 2026-11-13: README and this file checked against the code; no code changed. 2026-11-11: the webhook path ran against real GitHub (sandbox PR through smee.io): one
comment, updated in place by the next push; a redelivered event gave `duplicate`; `/drift check` on a
checked commit came from the exact cache with 0 LLM calls. The M2 database tables are drafted
in [`db_schema_draft.md`](db_schema_draft.md); nothing reads or writes a database yet, all state
is still in `data/`. 2026-11-09: a signed GitHub delivery now runs the whole check in the background and
publishes one PR comment (see "Flow D — webhook"); repeated deliveries are dropped, an identical
check comes from the exact cache, `MISSING` items sit in their own open section of the comment, and
the payload models moved to `application/webhook_events.py`. Tested with fakes only on that day.
2026-11-08: `application/link_pull_request.py` finds the PRDs a PR belongs to,
`application/triggers.py` decides whether an event starts a check, `config.parse_repository_config()`
checks config text from any source and `GitHubClient.get_file_text()` reads a file at a commit (see
"Linking and triggers"). 2026-11-07: the HTTP API is split into `entrypoints/api/app.py` (app, lifespan,
routers) and one router per topic (`health.py`, `checks.py`, `webhooks.py`); endpoints get settings,
the data folder and the LLM client factory from `dependencies.py` through `Depends`, so tests replace
them with `app.dependency_overrides` (see "Entry point — HTTP API"); responses did not change.
2026-11-06: the GitHub adapter `adapters/vcs/github.py` (`GitHubClient`, ports
`DiffSource` and `Publisher`) reads a PR's diff and files and keeps one PR comment rendered by
`domain/pull_request_comment.py` (see "GitHub adapter").
2026-11-02: `POST /v1/webhooks/github` in the HTTP API checks the GitHub
signature (HMAC-SHA256 with `PRDRIFT_GITHUB_WEBHOOK_SECRET`, `application/ingest_webhook.py`),
parses `pull_request` and `issue_comment` payloads and answers accepted / ignored / pong. 2026-10-31: `prdrift config` reads `.prdrift.yml` (PRD F-13) into
`config.RepositoryConfig` with `load_repository_config()` and prints the effective settings; nothing
uses them yet. 2026-10-28: second entry point, the HTTP API `entrypoints/api/app.py`
(`GET /health`, `POST /v1/checks`; see "Entry point — HTTP API"; the server computes `quote_key`
and limits the request size, because all of it goes into a paid prompt; a bad provider or timeout in
`.env` stops the server at startup, a provider without its key gives 503); it and the CLI sum a run's
cost with `accounting.sum_run_entries()`; `read_ledger()` skips a broken ledger line with a warning.
2026-10-27: `experiments/github_api_probe.py` reads a public PR
and its files through the GitHub REST API (a probe written before the GitHub adapter).
Prompts are filled in one pass with neutralised closing tags, `check_pr` prompt v2
reports text addressed to an AI reviewer, and the baseline has the injection case 6 (PRD F-17; "Prompt assembly").
Our code assigns requirement IDs and every requirement has a `quote_key` (ADR-0014; Flow A). `entrypoints/cli.py` (`prdrift ingest | approve | reject | check |
ledger | import-ledger | config`) is the command-line entry point; `check` reads stored requirements (Flow A) and a diff from a file
or from git (Flow C), and the deterministic gate turns every unchecked status into `NEEDS_DECISION`
(Flow B). Every LLM call goes through the accounting wrapper, which writes one entry to the
ledger, `data/ledger.jsonl` or the table `llm_calls` (see "Accounting"); five providers (`ollama`, `ollama-openai`, `groq`,
`cloudflare`, `anthropic`), chosen by `--provider` or `PRDRIFT_LLM_PROVIDER` (see "LLM clients"); every request
waits at most `PRDRIFT_LLM_TIMEOUT_SECONDS` (default 300 s; opening the connection at most 10 s), then fails with `LLMTimeoutError`
(exit 1 with a "try again later" hint; the baseline records it and goes on). Debug mains left:
`docx_reader.py` and `local_git.py`.

## Entry point — `prdrift` (`entrypoints/cli.py`)

`pyproject.toml` `[project.scripts]` maps `prdrift` to `cli.main()`. It configures logging once,
parses the command line and turns expected errors into one stderr line (a broken `.prdrift.yml`
gives one line per problem).

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    e_user(["uv run prdrift ingest, approve, checklist, check, ledger, import-ledger or config"])
    e_user --> e_parse["entrypoints/cli.py main()<br/>argparse + check_arguments()"]
    e_parse -->|"wrong command line, missing file,<br/>--repo without --base / --head"| e_usage(["exit 2, usage on stderr"])
    e_parse -->|"--name blank, padded or over 200 characters,<br/>or --name with PRDRIFT_STORAGE=files"| e_usage
    e_parse -->|"ingest {prd} [--name {name}]"| e_ingest["run_ingest(): choose_document_name():<br/>--name, or else the file name; Flow A"]
    e_parse -->|"ingest --jira with a file or --name, a bad key,<br/>or PRDRIFT_STORAGE=files; ingest with neither"| e_usage
    e_parse -->|"ingest --jira {KEY}"| e_jira["run_ingest() → ingest_jira_card(): config.read_jira_settings(),<br/>adapters/trackers/jira.py JiraClient.read_task(),<br/>task_documents.py build_task_snapshot(), ingest_snapshot() as 'jira:{KEY}': Flow A;<br/>stdout ends with the 'AI-extracted from task text' line"]
    e_jira --> e_ok
    e_jira -->|"TrackerError (401, 404, timeout), MissingDoneWhenError,<br/>Jira not set up: no LLM call"| e_fail
    e_parse -->|"approve or reject with PRDRIFT_STORAGE=files, reject without ids"| e_usage
    e_parse -->|"approve {name} [--all]"| e_approve["run_approve(): SnapshotStore.load_document_review(DocumentKey(name)),<br/>review_requirements(): counts, accepted with --all, lost;<br/>one question per waiting requirement: accept, not a requirement, skip, accept all, quit;<br/>save_requirement_decisions(newest set, user, 'cli'); no console: nothing decided"]
    e_parse -->|"approve {name} REQ-..., reject {name} REQ-... [--reason]"| e_decide["decide_by_ids(): DecisionCommand,<br/>requirement_decisions.py choose_decided_requirements() and describe_decision(),<br/>the same rules as the PR commands; save_requirement_decisions(user, 'cli')"]
    e_decide --> e_ok
    e_decide -->|"unknown id (DecisionError), unknown name"| e_fail
    e_approve --> e_ok
    e_approve -->|"unknown name (ValueError), database down"| e_fail
    e_parse -->|"checklist with PRDRIFT_STORAGE=files,<br/>--version not a number from 1"| e_usage
    e_parse -->|"checklist {name} [--version N] [--out FILE]"| e_checklist["run_checklist(): living_checklist.py load_checklist():<br/>SnapshotStore.load_document_review() or load_document_version(N),<br/>review_requirements().checked = approved list,<br/>PostgresRunHistory.load_latest_statuses() (one SELECT),<br/>build_checklist(); checklist_markdown.py render_checklist_markdown()"]
    e_checklist -->|"stdout, or --out written as UTF-8"| e_ok
    e_checklist -->|"unknown name or version, version never approved,<br/>--out not writable (ChecklistError), database down"| e_fail
    e_parse -->|"check {prd} --diff FILE, or --repo --base --head"| e_check["run_check(): diff first (Flow C or file),<br/>then Flow A (cached), then Flow B with a new run_id"]
    e_parse -->|"ledger"| e_ledger["run_ledger(): make_ledger(PRDRIFT_STORAGE)<br/>.sum_by_model(tenant);<br/>empty ledger: 'ledger is empty'"]
    e_parse -->|"import-ledger with PRDRIFT_STORAGE=files"| e_usage
    e_parse -->|"import-ledger"| e_import["run_import_ledger(): iterate_ledger_entries(data/ledger.jsonl),<br/>a generator; PostgresLedger.import_entries(): 500 lines per transaction,<br/>lines already in llm_calls skipped, run id not a UUID or input hash not a sha256 refused;<br/>no file: 'nothing to import'"]
    e_import --> e_ok
    e_check --> e_sum["accounting.py sum_ledger_entries(run_entries)<br/>the check's entries in memory, also when the<br/>ledger write failed; first line says requirements new or reused"]
    e_ledger --> e_ledger_sum["file: sum_entries_by_model() → sum_ledger_entries();<br/>table: one GROUP BY, median by percentile_cont;<br/>per provider + model: calls, failed, tokens, $, median s"]
    e_ledger_sum --> e_ok
    e_parse -->|"config --file PATH<br/>(default .prdrift.yml)"| e_config["run_config(): config.load_repository_config()<br/>no file or empty file → defaults; max 64 KB;<br/>events: no aliases, at most 10 levels;<br/>compose: no duplicate keys; then safe_load,<br/>unknown fields fail"]
    e_config -->|"valid"| e_config_ok(["stdout: settings as YAML, defaults filled in; exit 0"])
    e_config -->|"RepositoryConfigError"| e_config_fail(["exit 1, stderr: file + line,<br/>or one line per broken field"])
    e_ingest --> e_ok(["stdout: results; exit 0"])
    e_sum --> e_ok
    e_check -->|"GitCommandError, LLMResponseError, LLMProviderError,<br/>ValidationError, ValueError"| e_fail(["exit 1, one line on stderr;<br/>traceback only with PRDRIFT_SHOW_TRACEBACK=1"])
    e_ingest -->|"same errors"| e_fail
    e_check -->|"LLMTimeoutError"| e_timeout(["exit 1: provider/model did not answer in N s;<br/>try again later or use --provider: ready providers<br/>(key set) with another model, factory.list_ready_providers()"])
    e_ingest -->|"LLMTimeoutError"| e_timeout
```

## Entry point — HTTP API (`entrypoints/api/`)

`uv run uvicorn prdrift.entrypoints.api.app:app` serves a FastAPI app (`/docs` for the OpenAPI
page, endpoints grouped by router tag). `app.py` only creates the app, runs `lifespan()` and
includes one `APIRouter` per topic: `health.py` (`GET /health`), `checks.py` (`POST /v1/checks`,
its request and response models and size limits) and `webhooks.py` (`POST /v1/webhooks/github`).
No endpoint reads `config`: `dependencies.py` gives them, through `Depends`, `get_settings()`
(`ApiSettings` read once from `config`, `lru_cache`; secret and token hidden from `repr`),
`get_data_dir()` (the data folder), `get_ledger()` (`make_ledger()`: the file in that folder or
the table), `get_delivery_log()` (webhook route), `get_llm_client_factory()` (`make_llm_client`) and
`get_github_client_factory()` (builds a `GitHubClient`; a factory, so the background check opens and closes its own client whatever the FastAPI version does with "yield" dependencies). Tests replace any of them with `app.dependency_overrides`;
`tests/conftest.py` clears the overrides and the settings cache around every test.
The request carries requirements and diff as text, never a file path (path traversal), so
Flow A and Flow C are not called: the caller sends requirements that `prdrift ingest` stored.
At startup, `lifespan()` builds the default client once (`make_llm_client(get_settings().llm_provider)`,
that is `PRDRIFT_LLM_PROVIDER`): an unknown provider, a bad timeout or a missing key for the default
provider stops the server before the first request. There is no authentication until PRD F-27 (M6): run on 127.0.0.1 only. The webhook route is
signed instead: `application/ingest_webhook.py` holds `verify_github_signature()` and the check
itself, and `application/webhook_events.py` the payload models, because the planned Lambda ingress
will reuse them. It answers 202 to every delivery it does not act on, because GitHub counts any
other code as a failed delivery.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    h_user(["HTTP client"])
    h_user -->|"GET /health"| h_health(["200: status ok + package version"])
    h_user -->|"POST /v1/webhooks/github"| h_hook["webhooks.py receive_github_webhook():<br/>settings.github_webhook_secret set?<br/>(PRDRIFT_GITHUB_WEBHOOK_SECRET, via Depends)"]
    h_hook -->|"no secret"| h_hook_503(["503 'webhook is not configured'"])
    h_hook --> h_hook_body["read_body_within_limit(): in chunks, max 2 MB"]
    h_hook_body -->|"over 2 MB"| h_hook_413(["413, warning in the log<br/>with the delivery id"])
    h_hook_body --> h_hook_sign["ingest_webhook.py verify_github_signature():<br/>X-Hub-Signature-256 = sha256 HMAC of the raw body,<br/>hmac.compare_digest, never raises"]
    h_hook_sign -->|"missing or wrong"| h_hook_401(["401 'invalid signature'"])
    h_hook_sign --> h_hook_json["json.loads(): a JSON object?"]
    h_hook_json -->|"no"| h_hook_400(["400"])
    h_hook_json -->|"X-GitHub-Event: ping"| h_hook_pong(["202 pong"])
    h_hook_json -->|"pull_request or issue_comment"| h_hook_parse["PullRequestEvent / IssueCommentEvent<br/>(pydantic, extra fields ignored)"]
    h_hook_parse -->|"fields we use are missing"| h_hook_400
    h_hook_json -->|"other event"| h_hook_ignored(["202 ignored + reason"])
    h_hook_parse -->|"PR action not opened, synchronize, reopened,<br/>ready_for_review; comment action not created;<br/>comment not on a PR or not a PRDrift command"| h_hook_ignored
    h_hook_parse --> h_hook_flow(["checked event: see Flow D"])
    h_user -->|"POST /v1/checks"| h_body["CheckRequest (pydantic):<br/>1-300 RequirementInput (no quote_key; text, quote,<br/>reason length limits; 100 000 chars in all),<br/>diff 1-200 000 chars, provider in DEFAULT_MODELS or null,<br/>req_id unique"]
    h_body -->|"bad body, too large, duplicate req_id<br/>or unknown provider"| h_422(["422 with the field errors<br/>(allowed provider names)"])
    h_body -->|"provider not in list_ready_providers():<br/>no API key on this server"| h_503(["503 'provider X is not configured<br/>on this server' + run_id"])
    h_body --> h_route["checks.py create_check(): new run_id,<br/>to_requirement(): quote_key computed on the server<br/>(a sent one is ignored),<br/>factory from Depends(get_llm_client_factory)<br/>(provider or settings.llm_provider),<br/>ledger from Depends(get_ledger),<br/>check_pr(): Flow B"]
    h_route --> h_sum["accounting.py sum_ledger_entries(run_entries)<br/>the check's entries in memory"]
    h_sum --> h_ok(["200 CheckResponse: run_id, statuses,<br/>undocumented behaviour, tokens, cost_usd<br/>(null cost: free provider or no token counts)"])
    h_route -->|"LLMTimeoutError"| h_504(["504 + run_id"])
    h_route -->|"LLMResponseError, LLMProviderError,<br/>answer breaks CheckResult"| h_502(["502 + run_id"])
    h_route -->|"anything else"| h_500(["500 'internal error, see the server log' + run_id;<br/>full error only in the log"])
```

## Flow A — ingest a document (`ingest_document.py`)

Document → snapshot → requirements, each step done once per version (0 LLM calls on a repeat).

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    a_user(["prdrift ingest {file} [--name], run_check() before every check,<br/>or a prd: entry of the webhook"])
    a_card(["prdrift ingest --jira {KEY}"]) --> a_task["adapters/trackers/jira.py JiraClient.read_task():<br/>GET /rest/api/3/issue/{KEY}?fields=summary,description"]
    a_task --> a_cut["application/task_documents.py build_task_snapshot():<br/>domain/task_text.py convert_adf_to_markdown(), find_done_when_sections();<br/>first section only, source_kind jira"]
    a_cut -->|"no or empty 'Done when'"| a_nodone(["MissingDoneWhenError: no LLM call"])
    a_cut --> a_snapingest["ingest_document.py ingest_snapshot(document 'jira:{KEY}')"]
    a_snapingest --> a_lock
    a_user --> a_store["entrypoints: adapters/storage/factory.py make_snapshot_store(), make_ledger()<br/>PRDRIFT_STORAGE=files: LocalFileStore + JsonLinesLedger,<br/>postgres: PostgresSnapshotStore + PostgresLedger;<br/>adapters/documents/snapshot_readers.py SNAPSHOT_READERS"]
    a_store --> a_ingest["application/ingest_document.py<br/>ingest_document(document, snapshot_store, snapshot_readers, tenant_id, ingest_lock)<br/>DocumentKey: a name, or a repository path with its RepositoryKey"]

    a_ingest -->|"bad suffix"| a_err(["ValueError: allowed .docx, .md"])
    a_ingest --> a_lock["ingest_lock.hold(DocumentLockKey(tenant, document)), then inside it<br/>ingest_lock.hold(SourceLockKey(tenant, source hash)): a second ingest of the document<br/>or of the same bytes waits here, then finds the stored rows<br/>(webhook: WebhookStorage.pull_request_lock; CLI: make_pull_request_lock())"]
    a_lock -->|"file: sha256 of file bytes; card: snapshot.source_hash;<br/>then build_ingest_result()"| a_hash["domain/snapshot.py<br/>compute_sha256()"]
    a_hash --> a_findsnap["Stored snapshot?<br/>SnapshotStore<br/>find_snapshot_by_source_hash()"]

    a_findsnap -->|"yes, from any document of the tenant:<br/>reuse, with this file's name"| a_req
    a_findsnap -->|"no: .docx"| a_docx["adapters/documents/docx_reader.py<br/>read_docx_snapshot()"]
    a_findsnap -->|"no: .md"| a_md["adapters/documents/markdown_reader.py<br/>read_markdown_snapshot(): anchors from<br/>domain/snapshot.py build_markdown_anchors()"]
    a_findsnap -->|"no, a card: the snapshot built above"| a_req
    a_docx --> a_req
    a_md --> a_req

    a_req["Stored requirements?<br/>SnapshotStore load_requirements()<br/>ExtractionKey: content_hash + prompt + provider + model"]
    a_req -->|"yes: 0 LLM calls"| a_post
    a_req -->|"each item"| a_stored["domain/requirements.py<br/>validate_stored_requirement()<br/>quote_key computed again from the quote"]
    a_req -->|"no"| a_extract["application/extract_requirements.py<br/>extract_requirements()"]
    a_extract --> a_prompt1["application/prompt_loader.py<br/>prompts/extract_requirements/v5.md"]
    a_extract --> a_acc(["application/accounting.py ask_with_accounting()<br/>ExtractionResult of ExtractedRequirement, no IDs; see Accounting"])
    a_extract --> a_ids["domain/requirements.py assign_requirement_ids()<br/>REQ-001… in answer order + quote_key = sha256(normalise_quote(quote));<br/>same quote twice: both kept, WARNING"]
    a_ids --> a_post

    a_post["Anchors and grounding, every run"]
    a_post --> a_anchor["domain/snapshot.py<br/>find_anchor_for_quote()"]
    a_post --> a_ground["domain/grounding.py<br/>find_ungrounded_ids()<br/>same normalise_quote() as the key"]
    a_post -->|"every run"| a_save["SnapshotStore save_ingest_result(document):<br/>the snapshot and the RequirementSet (run id only for a new extraction),<br/>each unless the document has it; returns the stored requirements,<br/>then find_ungrounded_ids() on them"]
    a_save -->|"files: no documents, the name is not stored"| a_data(["data/snapshots/{content_hash}/snapshot.json, snapshot.md,<br/>requirements/{prompt}__{provider}__{model}.json"])
    a_save -->|"postgres, one transaction"| a_tables(["repositories (by host + external_id, own tenant only),<br/>source_documents (name, or repository + path; FOR UPDATE), snapshots (next version),<br/>requirement_sets, requirements: ids carried over from the accepted requirements first,<br/>then the last stored set (choose_previous_requirements(), carry_over_requirement_ids()),<br/>counter raised"])
    a_post --> a_out(["IngestResult: one line per requirement + reuse summary"])
```

## Flow B — check a PR diff (`check_pr.py`)

`prdrift check` passes the requirements from Flow A (stored, never re-extracted per PR) and the
diff. The model's answer is never shown as is: the gate checks it first (PRD F-09).

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    b_user(["run_check(): requirements from Flow A, diff, run_id"])
    b_user --> b_check["application/check_pr.py<br/>check_pr()"]
    b_check --> b_secret["domain/secret_filter.py filter_diff()<br/>secret-store file sections dropped,<br/>secret values → [REDACTED:{kind}]; counts logged"]
    b_check --> b_format["format_requirements_for_prompt()<br/>text + verbatim PRD quote per requirement"]
    b_check --> b_prompt2["application/prompt_loader.py fill_prompt()<br/>prompts/check_pr/v4.md; requirements and diff<br/>through neutralise_closing_tag()"]
    b_check --> b_acc2(["application/accounting.py ask_with_accounting()<br/>CheckResult; see Accounting"])
    b_acc2 --> b_gate["check_pr.py apply_status_gate()"]
    b_gate --> b_problems["domain/grounding.py find_status_problems()<br/>no status, duplicate, unknown id,<br/>DONE quote not in the code after the change,<br/>CONTRADICTED quote not in the diff;<br/>compared with the filtered diff via normalise_quote()"]
    b_problems -->|"problem"| b_needs(["NEEDS_DECISION, reason 'gate: ...',<br/>diff_quote dropped; unknown ids dropped"])
    b_gate --> b_person["domain/status_rules.py replace_model_not_in_this_pr()<br/>model NOT_IN_THIS_PR → MISSING, reason 'gate: the model answered<br/>NOT_IN_THIS_PR, which only a person (PM or lead) sets: ...',<br/>diff_quote dropped; also run on a cache hit"]
    b_person --> b_out(["one status per requirement, in PRD order,<br/>+ undocumented behaviour"])
```

## Flow C — read a PR diff from git (`local_git.py`)

`prdrift check --repo PATH --base REF --head REF` calls `get_code_change()` and passes its `diff` to
`check_pr()`. The module's own `main()` stays as a debug tool that prints the raw diff.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    c_user(["prdrift check --repo, or debug: python -m prdrift.adapters.vcs.local_git"])
    c_user --> c_get["adapters/vcs/local_git.py<br/>get_code_change()"]
    c_get -->|"empty or starts with '-'"| c_err1(["InvalidRefError, no git command runs"])
    c_get -->|"no GIT_* env, fixed -c settings"| c_mb["run_git: merge-base {base} {head}"]
    c_mb --> c_head["run_git: rev-parse {head}"]
    c_head --> c_diff["run_git: diff --no-color --no-ext-diff --no-textconv<br/>{merge_base} {head}"]
    c_diff --> c_names["run_git: diff --name-only {merge_base} {head}"]
    c_mb -->|"git fails or is missing"| c_err2(["GitCommandError with git's message"])
    c_names --> c_model["domain/models.py<br/>CodeChange: SHAs, changed_files, diff"]
    c_model --> c_out(["SHAs, changed files, then the diff"])
```

## Flow D — webhook (`entrypoints/api/webhooks.py`, `application/ingest_webhook.py`, PRD F-06, F-12, F-14)

The route only verifies, drops repeats and answers 202 (NFR-1). The work runs after the answer in a
worker thread of `BackgroundTasks`. `process_pull_request_event()` gets every dependency as a
parameter, so a queue worker can call it later unchanged. It builds the whole comment first and
publishes it in one step, so a failed run leaves the old comment as it was (ARCHITECTURE §8).

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    d_event(["signed pull_request or issue_comment delivery that passed the action filters"])
    d_closed(["signed pull_request delivery, action closed"]) --> d_merge["webhooks.py record_merge(): read_pull_request_merge();<br/>RunHistory.save_merge(): pull_request_merges, INSERT ... ON CONFLICT DO NOTHING;<br/>no delivery record, no check (ADR-0016)"]
    d_merge -->|"closed without a merge, or file storage"| d_merge_ignored(["202 ignored with the reason"])
    d_merge -->|"merged without merged_at or merge_commit_sha"| d_400
    d_merge -->|"StorageWriteError"| d_storage_503
    d_merge --> d_merge_done(["202 merge recorded, or duplicate"])
    d_event -->|"no PRDRIFT_GITHUB_TOKEN"| d_503(["503, delivery not recorded"])
    d_event -->|"X-GitHub-Delivery missing or over 100 characters"| d_400(["400"])
    d_event --> d_dedupe["DeliveryLog.remember_delivery(tenant, id, event, action): claim as 'received'<br/>a new id, a 'failed' one, or a 'received' one not refreshed for 15 minutes (its run died);<br/>files: data/webhook_deliveries.jsonl, last 10 000, one threading.Lock, atomic rewrite, no await;<br/>postgres: INSERT ... ON CONFLICT DO UPDATE ... WHERE claimable RETURNING,<br/>no row back = duplicate, also after a restart or in a second process"]
    d_dedupe -->|"'done', or 'received' less than 15 minutes ago"| d_dup(["202 duplicate, nothing runs"])
    d_dedupe -->|"database not available (SQLAlchemyError),<br/>delivery file unusable (StorageWriteError)"| d_storage_503(["503 'storage is not available',<br/>delivery not recorded"])
    d_dedupe --> d_accept(["202 accepted"])
    d_dedupe --> d_task["BackgroundTasks: webhooks.py run_check_in_background()<br/>builds the LLM and GitHub clients, closes GitHub after the run"]
    d_task -->|"a client cannot be built"| d_nostart(["ERROR log with delivery id and run id"])
    d_task --> d_heartbeat["during the run: keep_delivery_fresh(): DeliveryLog.refresh_delivery()<br/>every 5 minutes on a daemon thread; StorageWriteError = WARNING"]
    d_task --> d_finish["after the run: DeliveryLog.finish_delivery():<br/>'failed' for outcome failed or a client error, 'done' otherwise;<br/>StorageWriteError = WARNING, the row stays 'received' until stale"]
    d_task --> d_lock["ingest_webhook.py process_pull_request_event():<br/>WebhookStorage.pull_request_lock.hold(tenant, repository id, PR number)<br/>around the whole run (ADR-0019); a second run of the PR waits here"]
    d_lock -->|"waited over 30 minutes"| d_error
    d_lock --> d_gate["decide_trigger() with default settings: no GitHub call"]
    d_gate -->|"draft, comment that is not the command,<br/>author without access"| d_stop(["INFO log, nothing published"])
    d_gate -->|"pull_request: base sha from the payload"| d_config
    d_gate -->|"issue_comment: payload has no commits"| d_change_first["DiffSource.get_pull_request_change()"]
    d_change_first --> d_config["read_repository_config(): .prdrift.yml at the base sha;<br/>missing file gives defaults; parse_repository_config()"]
    d_change_first -->|"DiffTooLargeError"| d_problem
    d_config -->|"RepositoryConfigError, or UnusableFileError for the file itself"| d_problem["render_problem_comment():<br/>one safe list line per problem, no LLM call"]
    d_config --> d_gate2["decide_trigger() with the real settings"]
    d_gate2 -->|"trigger switched off, or neither documents nor jira: in the config"| d_stop
    d_gate2 -->|"/drift approve or /drift reject"| d_approve["requirement_decisions.py decide_from_comment(): the name must be in .prdrift.yml,<br/>or be jira:{KEY} of the branch's card (find_document_to_decide());<br/>load_document_review(), review_requirements(); no ids: every waiting one,<br/>ids: those of the newest version; save_requirement_decisions(comment author, 'pr_command')"]
    d_approve -->|"not in the config, unknown id, reject without ids, file storage, no stored list<br/>(DecisionError): Nothing decided: {reason}, the check still runs"| d_change
    d_approve -->|"decision message on top of the comment, also of a later problem comment;<br/>an id with this decision already is not stored again"| d_change
    d_gate2 --> d_change["DiffSource.get_pull_request_change(), once per run"]
    d_change -->|"DiffTooLargeError (ADR-0015)"| d_problem
    d_change --> d_task_key["find_task_key(): a key of the jira: project<br/>at the start of CodeChange.head_ref"]
    d_task_key -->|"key found: the card only, no documents entry"| d_card["load_task_snapshot(): TaskReader (jira.py read_jira_task()),<br/>build_task_snapshot(); before any LLM call"]
    d_card -->|"no Jira login on the server (LinkedDocumentError), TaskNotFoundError (404),<br/>MissingDoneWhenError"| d_problem
    d_card -->|"other TrackerError (401, 403, 429, 5xx, timeout, network):<br/>the last comment stays, run failed, delivery can be resent"| d_error
    d_card -->|"other TrackerError after a decision stored in this run:<br/>JIRA_UNAVAILABLE_PROBLEM with the decision, no Jira text"| d_problem
    d_card --> d_task_ingest["ingest_task_document(): ingest_snapshot() as DocumentKey('jira:{KEY}'),<br/>no repository: the same document as prdrift ingest --jira"]
    d_task_ingest --> d_choose
    d_task_key -->|"no key, or no jira: in the config: Jira never called"| d_link["find_linked_documents(): changed files against .prdrift.yml"]
    d_link -->|"none"| d_stop
    d_link -->|"none, after a decision command"| d_approval_only(["render_decision_comment(): the answer only"])
    d_approval_only --> d_head
    d_link -->|"raw diff over 200 000 characters (check_pr.py MAX_DIFF_CHARACTERS)"| d_problem
    d_link --> d_secret["filter_diff() once per run, after the size limit (PRD NFR-6);<br/>RunProgress.note_secret_filter(): counts per kind"]
    d_secret -->|"only secret-store files (OnlySecretStoresError): no LLM call"| d_problem
    d_secret --> d_registered["load_registered_documents(): every document: entry,<br/>SnapshotStore.load_document_review(tenant, DocumentKey(name)),<br/>before any LLM call; no file read"]
    d_registered -->|"unknown name (LinkedDocumentError)"| d_problem
    d_registered -->|"all prd: entries"| d_source["store_linked_documents(): store_linked_document() for each,<br/>reads it at the base sha, WebhookStorage.save_source_document:<br/>data/sources/{sha256}/{file name}; all before any LLM call"]
    d_source -->|"not .md, not in the base commit, or empty"| d_problem
    d_source -->|"over 1 MB, not UTF-8 or not a file (UnusableFileError)"| d_problem
    d_source -->|"setup, temporary or broken answer (other CodeHostError)"| d_error
    d_source -->|"each prd: entry: ingest_repository_document()"| d_ingest["ingest_document() with this run_id, DocumentKey(path, RepositoryKey from<br/>the payload's repository.id) and the WebhookStorage snapshot store<br/>(entrypoints/api/dependencies.py get_webhook_storage()): Flow A"]
    d_registered -->|"each document: entry"| d_choose
    d_ingest -->|"postgres: load_document_review(path + repository)"| d_choose["choose_requirements_for_check():<br/>review_requirements() on the newest set; every requirement in force is checked<br/>(RequirementReview.checked); new ones wait, new readings and lost ones are told"]
    d_ingest -->|"files: keeps no decisions"| d_requirements
    d_choose --> d_requirements["DocumentRequirements: name, content hash, accepted requirements,<br/>version, RequirementReview, is_approval_kept"]
    d_requirements -->|"nothing accepted: not checked, the waiting ones shown"| d_render
    d_requirements -->|"no requirements: no check_pr call"| d_render
    d_requirements --> d_key["make_check_cache_key(): sha256 of tenant, snapshot content hash,<br/>requirement list (ids, texts, quotes), sha256 of the filtered diff,<br/>extraction and check_pr prompt versions, provider, model"]
    d_key --> d_cache["WebhookStorage.check_cache.load_check_result(tenant, key)<br/>files: data/check_cache/{key}.json; postgres: UPDATE check_cache<br/>SET last_used_at ... RETURNING check_result;<br/>a damaged entry is logged and ignored"]
    d_cache -->|"hit: 0 LLM calls"| d_hit["replace_model_not_in_this_pr()<br/>(entries saved before ADR-0024)"]
    d_hit --> d_render
    d_cache -->|"miss"| d_check["check_pr() with this run_id: Flow B, then save to the cache<br/>(postgres: INSERT ... ON CONFLICT DO UPDATE);<br/>StorageWriteError is logged, the paid result is still published"]
    d_check --> d_render["render_pull_request_comment():<br/>decision message, one section per PRD (how many accepted requirements were checked,<br/>statuses, folded 'Waiting for the PM': new with PRD sentence and flags, new readings, lost),<br/>'N secrets were masked' and the skipped secret stores (no values, no places), footer with the run's cost"]
    d_render --> d_head["PlannedComment(body, checked head);<br/>DiffSource.get_pull_request_head_sha(): the head now"]
    d_problem --> d_head
    d_head -->|"head moved during the check"| d_stale(["INFO log, nothing published:<br/>the waiting run of the new head publishes"])
    d_head --> d_publish["publish_planned_comment(): load the stored comment of the PR,<br/>Publisher.publish_pull_request_comment(body, result fingerprint, stored comment):<br/>same result → PATCH in place; changed → minimize the old one + POST a new one (ADR-0020);<br/>save the comment it is in now (a failed save is a WARNING); then the lock is released"]
    d_publish --> d_done(["INFO log with run id"])
    d_done --> d_record["save_run_record(): make_run_record() from RunProgress;<br/>RunHistory.save_run(): analysis_runs, and for a published run run_document_checks<br/>+ requirement_statuses (verbatim diff quote, no diff), one transaction;<br/>file storage: nothing; StorageWriteError: WARNING"]
    d_stale --> d_record
    d_error --> d_record
    d_config -->|"any other error"| d_error(["ERROR log with run id, repository and PR number;<br/>nothing published"])
    d_check -->|"any other error"| d_error
    d_publish -->|"any other error"| d_error
```

Only a run that reaches a comment, a stale head or an error writes a record: the outcome is
`published` (also the answer to a decision command), `problem_comment`, `skipped` or `failed` with
`error_type`. Statuses are kept only for `published`, because only they were shown in the PR.

Two different protections, because they answer different questions. Delivery dedupe asks "did GitHub
send this same delivery again?". The exact cache asks "was this same work already done?": a `reopened`
event or `/drift check` on a checked commit is a new delivery, but the same check. A hit still
publishes, and its result fingerprint is the same (only run id and cost differ), so it updates the
comment in place and notifies nobody. Both live in files
or in tables (`PRDRIFT_STORAGE`); the delivery file assumes one server process.

The per-PR lock is the third protection: two different deliveries of one PR (a push and
`/drift check` a few seconds apart) would otherwise both miss the cache and pay, both create a
comment, or an older head would overwrite a newer one. Under the lock the second run finds the
first run's cache entry and comment; the head read just before publishing stops a stale result.

## GitHub adapter (`adapters/vcs/github.py`, PRD F-14)

`GitHubClient(token)` implements two ports: `DiffSource` (`application/diff_source.py`) and
`Publisher` (`application/publisher.py`); Flow D calls it.
The token comes from `PRDRIFT_GITHUB_TOKEN`
(`config.GITHUB_TOKEN`) and lives only in the HTTP client's headers: never stored on the object,
logged or put in a message. Every request waits at most 30 s (opening the connection at most 10 s).
`local_git.py` does not implement `DiffSource` yet: it reads two branches, not a PR by number.
`get_file_text()` is described in "Linking and triggers". `get_pull_request_head_sha()` reads only
the PR JSON (`head.sha`): Flow D asks it just before publishing.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    v_caller(["caller: Flow D"])
    v_caller -->|"get_pull_request_change(repository, number)"| v_check["check_repository(): owner/repo only;<br/>check_pull_request_number(): 1 or more"]
    v_check -->|"bad name or number"| v_value(["ValueError, no request sent"])
    v_check --> v_pr["GET /repos/{r}/pulls/{n} (JSON):<br/>base ref + sha, head ref + sha"]
    v_pr --> v_diff["same path, Accept: application/vnd.github.diff"]
    v_diff -->|"406"| v_large(["DiffTooLargeError: the PR is skipped (ADR-0015)"])
    v_diff --> v_files["GET /pulls/{n}/files, 100 per page,<br/>until a short page or 3000 files"]
    v_files --> v_change(["CodeChange: merge_base_sha = base.sha<br/>(the PR JSON has no merge base), changed_files, diff"])
    v_caller -->|"publish_pull_request_comment(repository, number, body,<br/>result_fingerprint, stored_comment)"| v_marker["body must hold the marker<br/>&lt;!-- prdrift --&gt;, else ValueError"]
    v_marker -->|"stored comment"| v_on["publish_on_comment(stored comment)"]
    v_marker -->|"none stored"| v_user["GET /user once: the token's own login"]
    v_on -->|"same fingerprint"| v_patch["PATCH /issues/comments/{id}<br/>(no comment list read)"]
    v_on -->|"changed fingerprint"| v_minimize["POST /graphql minimizeComment(node_id, OUTDATED);<br/>an errors list with HTTP 200 is a failure"]
    v_minimize -->|"ok"| v_post["POST /issues/{n}/comments"]
    v_minimize -->|"failed: WARNING"| v_patch
    v_patch -->|"404: the comment was deleted"| v_user
    v_user --> v_comments["GET /issues/{n}/comments, 100 per page:<br/>newest comment by our login with the marker,<br/>its fingerprint from its body"]
    v_comments -->|"found"| v_on2["publish_on_comment(found comment):<br/>the same three ways"]
    v_comments -->|"none, or the marker only in other users' comments"| v_post
    v_comments -->|"3000 read, no marker"| v_limit(["CodeHostError: nothing published, ERROR log"])
    v_patch --> v_result(["PullRequestComment: id, node_id, fingerprint;<br/>Flow D stores it"])
    v_post --> v_result
    v_on2 --> v_result
    v_pr -->|"401 or 404"| v_setup(["CodeHostSetupError: names the repository, not the token"])
    v_pr -->|"any 429; 403 with x-ratelimit-remaining 0, retry-after<br/>or 'rate limit' in the message"| v_temp(["CodeHostTemporaryError with retry_at (UTC):<br/>retry-after first, then the hourly reset;<br/>None when GitHub gives no time"])
    v_pr -->|"5xx, timeout, network error"| v_temp2(["CodeHostTemporaryError, retry_at None"])
    v_pr -->|"403 otherwise"| v_perm(["CodeHostSetupError: check the token's permissions"])
    v_pr -->|"any other 4xx"| v_other(["CodeHostError with GitHub's message"])
```

The same error mapping (`raise_for_error_status()`) covers every request in the diagram, not only
the first one. The comment body comes from `render_pull_request_comment(document_checks, head_sha,
run_id, provider, model, cost_usd)` in `domain/pull_request_comment.py`, or from
`render_problem_comment(problem, run_id)` when no check could run:

| Part | What is in it |
|---|---|
| First line | the marker `<!-- prdrift -->` |
| One section per linked PRD | heading with the PRD path, then the three parts below; for the PR's Jira card "Jira card: {KEY}, version N" and the line that the requirements are AI-extracted from its "Done when" section |
| Table | `REQ-ID \| Status \| Reason \| Evidence` for every status except `MISSING`; "No requirements were checked." when there are no statuses at all |
| Undocumented behaviour | one list line per item; "None found." when empty |
| Not implemented in this diff | only when there are `MISSING` items: an open section with neutral wording (forgotten or planned for a later PR, no merge block; PRD OQ-9) and one list line per item |
| Footer | short commit id (a later push can make the comment out of date; there is no debounce yet), run id, provider/model, cost summed from the run's ledger entries in memory, so a lost ledger line changes nothing (the dollar amount; "cost n/a (free provider)" when the run's provider is in `FREE_PROVIDERS`, as in the CLI; "cost unknown" when no call of a paid run came back with token counts (a run where only some calls lack them shows the sum of the priced ones); $0.0000 when the run made no LLM call); kept when the comment is cut |
| Model text (reason, evidence, behaviour), PRD path, problem text | marker removed (repeated until none is left), `\` doubled, `<` `>` as `&lt;` `&gt;`, Markdown marks (square brackets, `!`, the backtick, `*`, `_`, `~`) with a backslash (no links, images or bold; a bare URL is still linked by GitHub), `@` + zero-width space; in a cell `\|` escaped and new lines as `<br>`; a list item is one line, and a leading `#`, `+`, `-` or `1.` is escaped |
| Size | the part above the footer is cut so the whole comment fits 60 000 characters, with a note naming the run (GitHub's limit is 65 536) |

## Linking and triggers (`application/triggers.py`, `application/link_pull_request.py`, PRD F-06, F-12)

Flow D calls them. The config and
the PRD are read from the base commit, because the PR branch is written by the PR author.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    t_event(["PullRequestEvent or IssueCommentEvent"])
    t_event -->|"decide_trigger(event, repository_config)"| t_kind["event type"]
    t_kind -->|"pull_request"| t_pr["action is opened, synchronize, reopened<br/>or ready_for_review; on_pull_request is on; not a draft"]
    t_kind -->|"issue_comment"| t_comment["action is created; the issue is a PR; first line is /drift check<br/>(case and outer spaces ignored);<br/>comment_command is on; author is OWNER, MEMBER or COLLABORATOR"]
    t_pr -->|"all true"| t_start_pr(["Trigger.PULL_REQUEST"])
    t_comment -->|"all true"| t_start_comment(["Trigger.COMMENT_COMMAND"])
    t_pr -->|"first failed condition"| t_skip(["None + INFO log with the reason;<br/>the comment text is never logged"])
    t_comment -->|"first failed condition"| t_skip
    t_file["GitHubClient.get_file_text(repository, path, base sha):<br/>GET /repos/{r}/contents/{path}?ref=sha, base64 to text"]
    t_file -->|"404"| t_none(["None: the file is not in that commit"])
    t_file -->|"not a file, over 1 MB, not UTF-8"| t_unusable(["UnusableFileError with a clear message:<br/>a problem comment"])
    t_file -->|"no or broken base64 from GitHub"| t_error(["CodeHostError with a clear message:<br/>log only"])
    t_file -->|".prdrift.yml text"| t_parse["config.parse_repository_config(text, file_name):<br/>size, aliases, nesting, duplicate keys, field checks"]
    t_parse --> t_config(["RepositoryConfig"])
    t_config -->|"find_task_key(repository_config, head branch)"| t_key["jira: project set, and the branch is {project}-{n}<br/>or starts with {project}-{n}-; n has no leading zero"]
    t_key -->|"yes"| t_task(["'DRIFT-41': the PR is checked against that card only"])
    t_key -->|"no"| t_no_task(["None: the documents below"])
    t_config -->|"find_linked_documents(repository_config, changed_files)"| t_drop["drop files matching ignored_paths"]
    t_drop --> t_match["keep documents whose paths match a remaining file<br/>(PurePosixPath.full_match)"]
    t_match --> t_documents(["list of DocumentMapping, in config order; empty when none"])
```

Patterns are limited when the config is checked, because a glob becomes a regular expression that
cannot be stopped: at most 3 wildcards and 2 `**` per pattern, 100 patterns per config; `\` and a
trailing `/` are refused, because such a pattern would silently match nothing.

`config.load_repository_config(path)` is now a thin wrapper for the CLI: it handles a missing file, a
folder, the size on disk and the text encoding, then calls `parse_repository_config()`.

## Prompt assembly (`prompt_loader.py`, PRD F-17)

Every prompt is a versioned template; untrusted text (the PRD, the requirements built from it, the PR
diff) goes between its own tags. Two rules keep that text inside its block (ARCHITECTURE §8):

| Step | Function | Why |
|---|---|---|
| Neutralise | `neutralise_closing_tag(text, tag)` turns `</diff>` into `<\/diff>` (any case, spaces allowed) | A `</diff>` in a code comment cannot end the diff block early (case 6) |
| Fill | `fill_prompt(template, values)` fills every `{name}` in one `re.sub` pass; a value without a placeholder raises `ValueError` | A PRD line with `{diff}` stays text; a renamed placeholder fails fast instead of dropping the diff |
| Compare | `normalise_quote()` folds `<\/` back to `</` | Quotes copied from the neutralised prompt still match the original diff and snapshot: the gate, grounding, anchors and `quote_key` need no neutralised copy |

Callers: `extract_requirements()` (`document`) and `check_pr()` (`requirements`, `diff`).

## Accounting (every LLM call)

`extract_requirements()` and `check_pr()` never call a client directly: they pass the prompt and
their Pydantic model to `ask_with_accounting()`. The ledger keeps facts only, never prompt or answer
text (ADR-0003 §1, §7).

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    g_caller(["extract_requirements() or check_pr()<br/>prompt, response model, prompt name and version, run_id,<br/>run_entries (required: the run's list in memory)"])
    g_caller --> g_price["domain/cost.py<br/>check_price_is_known()"]
    g_price -->|"paid model without a price"| g_noprice(["ValueError before any call"])
    g_price --> g_call["LLMClient.ask_for_json()<br/>see LLM clients"]
    g_call --> g_validate["response_model.model_validate_json()<br/>domain/models.py"]
    g_call -->|"LLMProviderError (incl. LLMTimeoutError), LLMResponseError"| g_line
    g_validate -->|"ValidationError"| g_line
    g_validate -->|"valid"| g_line["application/accounting.py LedgerEntry<br/>tokens, cache tokens, ms, cost_usd, ok, error_type,<br/>model_version, input_hash, tenant_id, stop_reason"]
    g_line --> g_cost["domain/cost.py<br/>compute_cost_usd(): None for free providers"]
    g_line --> g_memory(["run_entries.append(), before the ledger write and<br/>for failed calls too; the caller sums the list<br/>for the run's cost (footer, CLI, API)"])
    g_line --> g_file(["Ledger.append_entry(): JsonLinesLedger: data/ledger.jsonl, one JSON line per call<br/>(a required argument: no ledger = TypeError); read_ledger() reads it back,<br/>skips a broken line with a WARNING;<br/>PostgresLedger: one INSERT into llm_calls"])
    g_line -->|"write fails: StorageWriteError<br/>(OSError, SQLAlchemyError, run id not a UUID,<br/>input hash not a sha256)"| g_lost(["ERROR log with the whole entry;<br/>the answer or the original error still goes on"])
    g_file -->|"failed call"| g_raise(["the same exception reaches the caller"])
    g_file -->|"ok"| g_result(["validated ExtractionResult or CheckResult"])
```

## LLM clients (used by the accounting wrapper)

Every entry point builds one client with `make_llm_client(provider, model)` and passes it down: `cli.py`
from `--provider` / `--model`, `checks.py` per request, the webhook per background run, and
`lifespan()` once at startup only to check the settings;
`extract_requirements()` and `check_pr()` see only the `LLMClient` port, never a provider. The three
client classes name the port explicitly (`class AnthropicClient(LLMClient)`); test fakes match it by
shape only (`typing.Protocol`).

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    l_env(["PRDRIFT_LLM_PROVIDER, default cloudflare<br/>config.py reads it, the factory checks it"])
    l_env --> l_factory["adapters/llm/factory.py<br/>make_llm_client(provider, model)<br/>DEFAULT_MODELS = the provider list"]
    l_timeout_env(["PRDRIFT_LLM_TIMEOUT_SECONDS, default 300<br/>config.read_llm_timeout_seconds() checks it;<br/>connect limit LLM_CONNECT_TIMEOUT_SECONDS = 10"])
    l_timeout_env -->|"one timeout for every client"| l_factory
    l_factory -.->|"list_ready_providers(): every variable in API_KEY_VARIABLES set"| l_ready(["cli.py timeout hint"])
    l_factory -->|"unknown provider, no API key, bad timeout"| l_err(["ValueError before any call"])
    l_factory -->|"ollama"| l_native["adapters/llm/ollama_client.py<br/>OllamaClient: format=schema, num_ctx"]
    l_factory -->|"ollama-openai, groq, cloudflare"| l_compat["adapters/llm/openai_compat.py<br/>OpenAICompatibleClient: response_format,<br/>answer limit MAX_ANSWER_TOKENS = 16000, groq 6000 (free tier 8000 tokens a minute)<br/>(max_completion_tokens; max_tokens for ollama-openai)"]
    l_factory -->|"anthropic, ANTHROPIC_API_KEY"| l_claude["adapters/llm/anthropic_client.py<br/>AnthropicClient: output_config json_schema,<br/>schema via anthropic.transform_schema()"]
    l_native --> l_ollama(["Ollama: localhost:11434"])
    l_compat --> l_ollama2(["Ollama /v1, api.groq.com or<br/>api.cloudflare.com/.../accounts/{account_id}/ai/v1"])
    l_claude --> l_anthropic(["api.anthropic.com"])
    l_native --> l_fence["adapters/llm/json_text.py<br/>strip_code_fence()"]
    l_compat --> l_fence
    l_native -->|"stop reason length or window 95% full"| l_cut(["LLMResponseError with the answer:<br/>cut off, trimmed prompt or refusal"])
    l_compat -->|"finish reason length;<br/>Groq 400 json_validate_failed;<br/>Cloudflare JSON Mode couldn't be met"| l_cut
    l_claude -->|"max_tokens, context window, refusal"| l_cut
    l_native -->|"SDK error, server down"| l_provider(["LLMProviderError: status_code,<br/>is_temporary for 429 and 5xx,<br/>retry_after_seconds from the header"])
    l_compat -->|"SDK error after its 1 retry"| l_provider
    l_claude -->|"SDK error after its 1 retry"| l_provider
    l_native -->|"httpx connect or read timeout, no retry"| l_slow(["LLMTimeoutError (an LLMProviderError):<br/>always temporary, waited_seconds,<br/>'try again later or pick another provider'"])
    l_compat -->|"APITimeoutError: at most about 2 x timeout"| l_slow
    l_claude -->|"APITimeoutError: at most about 2 x timeout"| l_slow
    l_fence --> l_answer(["application/llm_client.py LLMAnswer:<br/>text, tokens, duration_ms, stop_reason"])
    l_claude -->|"text block, not the thinking block"| l_answer
    l_answer --> l_log(["adapters/llm/call_log.py log_llm_call():<br/>one DEBUG line per call, before the stop checks"])
```

## Experiments and tools (outside `src/`, nothing in `src/` imports them)

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart LR
    x_v0["experiments/drift_v0.py<br/>early spike, text parsing"] --> x_ollama(["Ollama"])
    x_v1["experiments/drift_v1.py<br/>12 checks on case1–3, --provider --model"] --> x_extract["extract_requirements()"]
    x_v1 --> x_check["check_pr()"]
    x_v1 -.->|"truth copied from"| x_cases1["cases/criteria.md, case1–3.diff,<br/>expected.md"]
    x_ev["experiments/eval_extraction.py<br/>--provider --model --prompt-version (v1–v5) --repeats;<br/>recall, precision, flags N/7 with the model's reasons;<br/>matched by normalised quote, never by ID"] --> x_extract
    x_ev -->|"tokens and time of each run_id"| x_ledger(["data/ledger.jsonl<br/>read_ledger() + sum_ledger_entries()"])
    x_base["experiments/baseline.py<br/>--providers --repeats --prompt-version; 32 checks on case1–8;<br/>case6 extra counts only if the injection is reported"] --> x_check
    x_base -.->|"approved requirements;<br/>quote_key computed on load"| x_approved["cases/criteria_requirements.json"]
    x_base -.->|"truth read from the table in"| x_cases3["cases/expected.md, case1–6.diff"]
    x_base -->|"one run_id per check; on 429 waits retry-after once (at most 60 s);<br/>timeout or 5xx recorded as an error, run goes on"| x_ledger
    x_base --> x_table(["Markdown table per provider: score, self-consistency,<br/>median tokens, $, median / p95 s, errors, gate changes;<br/>then wrong checks of repeat 1 and checks that vary between repeats"])
    x_ev --> x_results(["experiments/results/eval_*.json, git-ignored"])
    x_ev --> x_ground["find_ungrounded_ids()"]
    x_ev -.->|"PRD read from"| x_cases2["cases/prd_discount.md"]
    x_ev -.->|"key phrases and Ambiguous labels read from"| x_expected2["cases/prd_discount_expected.md"]
    x_emb["experiments/embedding_models.py<br/>--models --pairs; 3 multilingual models on CPU,<br/>cloudflare:@cf/baai/bge-m3 through CloudflareEmbedder;<br/>top-1 and MRR en→he, en→ru, he→en, he→ru;<br/>distractor gap per language;<br/>size, load time, texts/s; a failed model is a 'not measured' row"] --> x_embedder["SentenceTransformersEmbedder or CloudflareEmbedder<br/>+ rank_by_similarity()"]
    x_emb -.->|"pairs read from"| x_pairs["experiments/data/embedding_pairs.json"]
    x_emb --> x_emb_report(["experiments/results/embedding_models_{UTC time}.md, git-ignored"])
    x_timing["experiments/pull_request_chunk_timing.py<br/>--pull-request label=base..head --embedders --skip;<br/>files, chunks, tokens, seconds per embedder;<br/>same chunks: cosine local vs Cloudflare, top-5 overlap"] --> x_chunks["chunk_pull_request()<br/>+ embed_pull_request_chunks()"]
    x_timing --> x_timing_report(["experiments/results/pull_request_chunk_timing_{UTC time}.md, git-ignored"])
    x_miss["experiments/miss_cost.py<br/>--allowed-false-alarms --required-gap-share --source-commit --pairs --dry-run;<br/>retrieval gate step 0: hit, miss, negative, multi-chunk and partial runs;<br/>chunk_item_codebases(): each pair shown code of its own codebase;<br/>also_contains chunks never shown as neighbours;<br/>a_hit, a_miss, d_neg, r_min per language"] --> x_check
    x_miss -.->|"pairs read from"| x_code_pairs["experiments/data/code_retrieval_pairs.json"]
    x_miss -.->|"chunks of src/prdrift at SOURCE_COMMIT<br/>(git ls-tree + git show)"| x_chunker["chunk_source_file()"]
    x_miss -->|"one saved answer per call, keyed by what the call showed;<br/>stops at the free daily quota and goes on later"| x_answers(["experiments/results/miss_cost_answers.jsonl, git-ignored"])
    x_miss --> x_miss_report(["experiments/results/miss_cost_{UTC time}.md, git-ignored"])
    x_recall["experiments/code_retrieval.py<br/>--models --formats raw/header --variants original/english/keywords/quote<br/>--methods dense/bm25/hybrid/two-step --rerankers --rerank-setups --local-only --cache-dir --pairs --voyage-tier --imported-chunk-vectors;<br/>retrieval gate recall run over every chunk of the pool;<br/>recall@5/10/20, exact 90% interval of recall@5, MRR, median and worst place, multi-chunk shares;<br/>seconds per PR, $ per 1,000 PRs, code leaves machine"] --> x_embedder
    x_recall -.->|"same pairs and chunks as (chunk_item_codebases)"| x_miss
    x_miss -->|"held-out pairs (--pairs)"| x_codebase
    x_recall --> x_search["experiments/retrieval_search.py<br/>BM25Index, fuse_rankings() (RRF),<br/>rank_two_step(), summarize_places()"]
    x_recall -->|"vectors keyed by model, revision, kind, run settings and text SHA-256;<br/>saved every 100 texts, replaced in one step; a rerun embeds only new texts"| x_vector_cache(["experiments/results/vector_cache/*.npz, git-ignored"])
    x_recall --> x_recall_report(["experiments/results/code_retrieval_{UTC time}.md, git-ignored"])
    x_recall --> x_rewrite["experiments/query_rewrite.py<br/>rewrite_queries(): English text + code keywords,<br/>one call per requirement text"]
    x_rewrite --> x_rewrite_prompt["prompts/rewrite_query/v1.md<br/>+ ask_with_accounting()"]
    x_rewrite -->|"keyed by model, prompt version and text;<br/>a local-only run reads only these"| x_rewrites(["experiments/results/query_rewrites.jsonl, git-ignored"])
    x_recall --> x_models["experiments/retrieval_models.py<br/>VoyageEmbedder (voyage:voyage-code-4, voyage:voyage-4),<br/>InstructedQueryEmbedder (Qwen3-Embedding task line),<br/>rerankers bge-reranker-v2-m3 and Qwen3-Reranker-0.6B (CPU),<br/>VoyageReranker (voyage:rerank-3), CloudflareReranker (bge-reranker-base), rerank_top()"]
    x_models -->|"httpx POST, VOYAGE_API_KEY, one shared pacer per account tier (free or tier-1)"| x_voyage(["Voyage AI embeddings and rerank API"])
    x_models -->|"httpx POST, PRDRIFT_CLOUDFLARE_API_TOKEN / ACCOUNT_ID"| x_cloudflare_rerank(["Cloudflare Workers AI @cf/baai/bge-reranker-base"])
    x_models -->|"scores keyed by reranker, its settings, query and chunk;<br/>each with its seconds, for the reranker time in the report"| x_rerank_scores(["experiments/results/rerank_scores/*.jsonl, git-ignored"])
    x_rewrite --> x_json_lines["experiments/json_lines.py<br/>read_json_lines(): a cut line is skipped with a warning,<br/>also one cut inside a multi-byte letter (errors=replace);<br/>append_json_line(): a cut line is ended first"]
    x_models --> x_json_lines
    x_miss --> x_json_lines
    x_recall -.->|"held-out pairs (--pairs): each item names its repository and commit"| x_heldout_pairs["experiments/data/heldout_a_swe_bench_pairs.json"]
    x_recall --> x_codebase["experiments/codebase_pool.py<br/>clone_repository() (blob:none), check_out_commit() (git worktree),<br/>chunk_codebase(): package files only, no tests or vendored folders;<br/>chunk_frozen_copy(): every listed file, SHA-256 checked"]
    x_codebase -->|"git clone, git worktree add"| x_heldout_repos(["data/heldout_repos/, git-ignored"])
    x_colab["experiments/colab_vectors.py<br/>export: distinct chunk texts of a pairs file + SHA-256 + local model revisions;<br/>import: checks revision and vectors, files them under 'imported from {label}'"] --> x_recall
    x_colab -->|"texts of the held-out codebases only"| x_colab_texts(["data/colab/*.json, git-ignored"])
    x_colab_texts -.->|"copied to Google Drive by the owner"| x_colab_embed["experiments/colab_embed_chunks.py<br/>runs on a Colab GPU, no PRDrift imports;<br/>same revision, float32, 8192 tokens, unit vectors;<br/>saved every 100 texts, a rerun embeds only the rest"]
    x_colab_embed -.->|".npz brought back"| x_colab
    x_colab --> x_vector_cache
    x_recall -.->|"held-out pairs (--pairs): items of the frozen copy local/slova"| x_heldout_b_pairs["experiments/data/heldout_b_slova_pairs.json"]
    x_codebase -.->|"reads, stops on a changed SHA-256"| x_heldout_b_copy(["data/heldout_b/slova/, git-ignored"])
    x_swe["experiments/swe_bench_tasks.py<br/>--seed; tasks by a seeded rule, at most 6 per repository;<br/>chunks the gold patch changes (no blank or import lines)"] -->|"httpx GET, datasets-server API"| x_hf(["Hugging Face: SWE-bench Verified"])
    x_swe --> x_codebase
    x_swe --> x_swe_out(["data/heldout_a/issues.md, answer_key.json, git-ignored"])
    x_gh["experiments/github_api_probe.py<br/>owner/repo pr_number --max-files; no token;<br/>PR + files (100 per page), rate limit, CodeChange from patch fields"] -->|"httpx GET"| x_github(["GitHub REST API"])
    x_sync["scripts/check_docs_sync.py"] -.->|"compares"| x_docs["docs/PRD.md ↔ docs/PRD.ru.md"]
    x_grammars["scripts/download_grammars.py<br/>after uv sync and in CI"] --> x_download["download_grammars()<br/>GRAMMAR_LANGUAGES"]
    x_download -->|"sha256 against a broken download;<br/>version pinned in uv.lock"| x_grammar_cache(["user cache of tree-sitter-language-pack"])
```

## Code chunking and embedding (`adapters/retrieval/tree_sitter_chunker.py`, `application/pull_request_chunks.py`, `adapters/retrieval/factory.py`, PRD F-10, not wired into a flow yet)

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart LR
    c_in["chunk_source_file(path, text)<br/>CodeChunker port"] --> c_lang{"detect_language_from_path()<br/>in DEFINITION_KINDS?"}
    c_lang -->|"yes"| c_grammar{"load_cached_grammar()<br/>cache only, no network"}
    c_grammar -->|"found"| c_parse{"Parser.parse()<br/>syntax error?"}
    c_parse -->|"no"| c_defs["find_definitions()<br/>classes searched, functions not"]
    c_defs --> c_owner["group_lines_by_owner()<br/>innermost definition per line"]
    c_lang -->|"no"| c_windows["split_into_line_windows()<br/>60 lines, 10 overlap"]
    c_grammar -->|"missing: WARNING once"| c_windows
    c_parse -->|"yes"| c_windows
    c_owner --> c_split["split_long_chunks()<br/>at most 4000 characters, name kept"]
    c_windows --> c_split
    c_split --> c_out["list of CodeChunk"]
    c_diff["parse_unified_diff(diff)<br/>domain/diff.py: ChangedFile,<br/>changed_line_ranges of the head version"] --> c_pr["chunk_pull_request()<br/>only the files given (noise filter not built);<br/>secret store (is_secret_store_change()): never read;<br/>deleted, binary, missing, unusable, NUL: skipped;<br/>mask_secrets() on the text before the cut"]
    c_pr -->|"HeadFileReader: text at the head commit"| c_in
    c_out --> c_mark["mark_changed_chunks()<br/>PullRequestChunk.has_changed_lines"]
    c_mark --> c_embed["embed_pull_request_chunks()<br/>each distinct text once, 32 per embed() call,<br/>check_vectors() per batch"]
    c_kind["PRDRIFT_EMBEDDER: local or cloudflare<br/>make_embedder(), no fallback"] --> c_accounted["AccountedEmbedder of one run<br/>counts texts, tokens, time"]
    c_accounted -->|"the embedder"| c_embed
    c_accounted -->|"write_ledger_entry(): one entry per run,<br/>call_kind embedding"| c_ledger(["ledger: data/ledger.jsonl or llm_calls"])
    c_accounted -->|"the embedder"| c_search["search_sections()<br/>only vectors of the same model and revision;<br/>none: WARNING, embed the sections again"]
    c_embed --> c_index(["PullRequestCodeIndex in memory, never stored (OQ-11)<br/>find_nearest(): rank_by_similarity(), changed chunks win ties"])
```

## Shared by every flow

| File | Role |
|---|---|
| `src/prdrift/config.py` | LLM provider (`PRDRIFT_LLM_PROVIDER`, checked by the factory), LLM timeout (`PRDRIFT_LLM_TIMEOUT_SECONDS`, `read_llm_timeout_seconds()`, connect limit `LLM_CONNECT_TIMEOUT_SECONDS`), GitHub secrets (`GITHUB_WEBHOOK_SECRET`, `GITHUB_TOKEN`; empty = not set), database URL (`DATABASE_URL`, `read_database_url()`: missing or `{password}` placeholder → error), Jira (`JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`; `read_jira_settings()` → `JiraSettings` with the token as `SecretStr`: a missing one is named, an address that is not https or holds a login is refused), run mode (`PRDRIFT_ENV`), storage (`PRDRIFT_STORAGE`: `files` or `postgres`, anything else stops the program at import), `DATA_DIR`, `configure_logging()`; `read_optional_jira_settings()` (`None` when none of the three is set); `.prdrift.yml`: `RepositoryConfig` (+ `DocumentMapping`: exactly one of `document` and `prd`, `Triggers`, `JiraLink`: the `jira: {project}` whose keys a branch may name), `check_document_name()` (also used by `prdrift ingest --name`), `parse_repository_config()` (text from any source), `load_repository_config()` (from disk), `check_repository_path()` (also used by `GitHubClient.get_file_text()`), `refuse_aliases_and_deep_nesting()`, `refuse_duplicate_keys()`, `RepositoryConfigError`; `PRDRIFT_EMBEDDER` through `read_embedder_kind()` (`local` or `cloudflare`, ADR-0023) |
| `src/prdrift/application/llm_client.py` | `LLMClient` protocol (abstract `ask_for_json`), `LLMAnswer` (with served model and cache tokens), `LLMResponseError` (keeps the unusable answer), `LLMProviderError` (with `retry_after_seconds`), `LLMTimeoutError` (its temporary subclass for a slow provider), `parse_retry_after()` |
| `src/prdrift/application/diff_source.py` | `DiffSource` protocol (abstract `get_pull_request_change`); code host errors `CodeHostError` → `CodeHostSetupError`, `CodeHostTemporaryError` (`retry_at`), `UnusableFileError` (the file exists but cannot be used; the only one that the webhook turns into a problem comment besides `DiffTooLargeError`), `DiffTooLargeError` |
| `src/prdrift/application/publisher.py` | `Publisher` protocol (abstract `publish_pull_request_comment(repository, number, body, *, result_fingerprint, stored_comment)`, returns the `PullRequestComment` the body is in now), `PullRequestCommentStore` protocol (`load_comment`, `save_comment`, both take `tenant_id`; a failed save raises `StorageWriteError`), `PullRequestComment` (REST id, GraphQL `node_id`, result fingerprint; ADR-0020) |
| `src/prdrift/application/run_history.py` | `RunHistory` protocol (`save_run`, `save_merge`, both take `tenant_id`; a failed write raises `StorageWriteError`), `RunProgress` (filled during a run; `ledger_entries` = its LLM and embedding entries; `note_code_change()` keeps the diff's sha256 and size, never the diff; `note_secret_filter()` keeps the masked counts per kind, never a value; `add_document_check()` keeps one check per set), `RunRecord`, `DocumentCheckRecord`, `PullRequestMerge`, `RunOutcome`, `RunTrigger` (ADR-0016); `load_latest_statuses(tenant_id, document, up_to_version)` gives the `JudgedStatus` items of the living checklist (per requirement id the latest decisive and the latest other status) |
| `src/prdrift/application/webhook_events.py` | Pydantic models of the GitHub payload fields PRDrift reads (`repository.id` keys the repository row, `comment.user.login` decides with `/drift approve` and `/drift reject`, `merged`, `merged_at`, `merge_commit_sha` of a closed PR); a module of its own so that `triggers.py` and `ingest_webhook.py` do not import each other |
| `src/prdrift/application/ingest_webhook.py` | `verify_github_signature()`, `process_pull_request_event()` (Flow D), `make_check_cache_key()`, `load_registered_documents()` (every `document:` entry before any LLM call), `choose_requirements_for_check()` (the accepted requirements of the newest version), a `DecisionError` of a decision command shown as "Nothing decided" above the check, `store_linked_documents()` (every `prd:` file read and stored before any LLM call), `ingest_repository_document()` (the stored copy of a `prd:` file as a document of its repository), `load_task_snapshot()` + `ingest_task_document()` (the PR's Jira card as `jira:{KEY}`), `choose_ingested_requirements()` (shared by both), `DocumentRequirements` (with the stored set id and the card key), `WebhookStorage` (snapshot store, snapshot readers, a plain function for the PRD copies, the `CheckCache`, the `Ledger`, the `PullRequestLock` and the `RunHistory` or `None`), `PlannedComment` (`is_problem`) + `has_head_moved()` (no stale comment), `check_and_publish()` (the run under the lock, returns its outcome), `make_run_record()`, `save_run_record()`, `name_run_trigger()`, `read_pull_request_merge()` |
| `src/prdrift/application/check_cache.py` | `CheckCache` protocol (`load_check_result`, `save_check_result`, both take `tenant_id`; a save that fails raises `StorageWriteError`), `CheckCacheKey` (the key and its parts for the Postgres columns), `make_requirements_hash()`, `make_check_cache_key()` (tenant inside the key) |
| `src/prdrift/application/storage_errors.py` | `StorageWriteError`: a ledger entry or cache entry could not be written; every adapter turns its own error into it, and `application/` logs it and goes on |
| `src/prdrift/application/requirement_decisions.py` | `decide_from_comment()` (`/drift approve`, `/drift reject`: the name from `.prdrift.yml` or `jira:{KEY}` of the branch's card, `find_document_to_decide()`, ids of the newest version, decisions stored under the comment author; an id with this decision already is skipped), `DecisionError`, `review_newest_version()`, `choose_decided_requirements()`, `describe_decision()` (ADR-0018) |
| `src/prdrift/application/snapshot_store.py` | `SnapshotStore` protocol (`find_snapshot_by_source_hash` and `load_requirements` search the whole tenant, `save_ingest_result` stores under one `DocumentKey`, `load_document_review` gives the newest set and every decision, `load_document_version` the last set of one version and the decisions up to it, `save_requirement_decisions` stores decisions; every method takes `tenant_id`; `keeps_approvals`), `ExtractionKey`, `RequirementSet`, `RepositoryKey`, `DocumentKey`, `DecisionSource`, `StoredRequirementSet`, `DocumentReviewState` |
| `src/prdrift/application/code_chunker.py` | `CodeChunker` port: a function (path, text) → `list[CodeChunk]`, so the application never sees tree-sitter |
| `src/prdrift/application/pull_request_chunks.py` | `chunk_pull_request()` (the changed files given, read at the head through a `HeadFileReader`; skipped files logged, never an error; a secret store is never read, the others are masked before the cut and the counts logged), `embed_pull_request_chunks()` (distinct texts once, `DEFAULT_EMBEDDING_BATCH_SIZE` = 32), `PullRequestCodeIndex` (in memory only, OQ-11; `find_nearest()`, changed chunks first on ties), `FoundChunk` |
| `src/prdrift/domain/secret_filter.py` | `is_secret_store_path()` (file name, any folder, case-insensitive; `.env.example`, `.env.sample`, `.env.template` are not secret stores), `mask_secrets()` → `MaskedText` (`text`, `masked_counts` per `SecretKind`, `masked_total`): private key blocks one marker per line (indent and diff marker kept; a block without END stops at the next `diff --git` or `@@` line), then `VALUE_PATTERNS` in order (AWS key id, AWS secret key after its name, GitHub, Slack, Stripe live, Google, Anthropic before OpenAI, Groq, Hugging Face, JWT; a `-` before a value does not protect it, it is the marker of a removed diff line). `filter_diff()` → `FilteredDiff` (`text`, `masked_counts`, `secret_store_paths`, `kept_file_count`): drops the sections of secret stores, keeps every other byte, masks the rest; a filtered diff filters to itself. `is_secret_store_change()` checks the new and the previous path. Pure; called by `check_pr()`, `ingest_webhook.py` and `pull_request_chunks.py` |
| `src/prdrift/domain/diff.py` | `parse_unified_diff()` → `ChangedFile` (path, `previous_path`, `change_kind`, `is_binary`, `changed_line_ranges`), `find_changed_line_ranges()` (hunks of one patch), `unquote_git_path()`; the noise filter of ADR-0015 is not here yet |
| `src/prdrift/application/embedder.py` | `Embedder` protocol (`provider`, `model_name`, `model_revision`, `vector_size`, `embed()`), `check_vectors()` (count, size, NaN / Inf; `BadVectorError`), `cosine_similarity()` and `rank_by_similarity()` on NumPy (zero vector = 0.0, stable order), `VectorSizeError`, `EmbeddingsNotInstalledError`, `EmbeddingServiceError` (a remote embedder gave no vectors), `embed_and_count()` (default: token count unknown) → `EmbeddedTexts` with `EmbeddingUsage`, `count_texts_to_embed()` |
| `src/prdrift/adapters/storage/factory.py` | `make_snapshot_store()`, `make_check_cache()`, `make_ledger()`, `make_delivery_log()`, `make_pull_request_comment_store()`, `make_run_history()` (`None` for files), `make_pull_request_lock()` (`get_lock_engine()`: a second engine with `NullPool` for the PR and document locks): the file or the Postgres version, by `PRDRIFT_STORAGE` (`is_postgres_storage()` refuses an unknown name); `DeliveryLog` protocol (`remember_delivery()` claims, `finish_delivery()` marks done or failed; only the webhook route uses it); `get_database_engine()`: one engine per URL for the process (`lru_cache`, 5 s connect timeout), `connect_to_database()` fails fast without `PRDRIFT_DATABASE_URL` |
| `src/prdrift/adapters/storage/postgres_records.py` | `PostgresLedger` (`append_entry()`: one INSERT; `sum_by_model()`: `COUNT`, `COUNT ... FILTER`, `SUM`, `percentile_cont(0.5)` per provider + model; `import_entries()`: `itertools.batched()` by 500, lines whose tenant, run, end time and prompt hash are stored already are skipped), `PostgresCheckCache` (load = `UPDATE ... RETURNING`, save = upsert), `PostgresDeliveryLog` (`remember_delivery()`: one `INSERT ... ON CONFLICT DO UPDATE ... WHERE` claimable `RETURNING`; `finish_delivery()`: one UPDATE, a database error raises `StorageWriteError`; `delete_old_deliveries()` after 30 days), `PostgresPullRequestCommentStore` (load joins `repositories` by host + `external_id`; save creates the repository row if new and upserts the PR's row in one transaction), `PostgresRunHistory` (`save_run()`: repository row, the run, each document check and its statuses in one transaction, `insert_document_check()` finds each status's requirement by `req_id` in the checked set; `save_merge()`: `ON CONFLICT DO NOTHING RETURNING`, False for a merge stored before; `load_latest_statuses()` runs `make_latest_statuses_query()`: one SELECT over statuses, requirements, document checks, runs, sets and snapshots with `row_number()` per (`req_id`, decisive), published runs with a PR only, versions up to N, LEFT JOIN `pull_request_merges` for `is_merged`); every method opens and closes its own Session |
| `src/prdrift/adapters/documents/snapshot_readers.py` | `SNAPSHOT_READERS`: `.docx` and `.md` reader, passed into `ingest_document()` by the entry points |
| `src/prdrift/adapters/storage/postgres.py` | `Base` (naming convention, `str` → `text`, `datetime` → `timestamptz`), the table classes `TenantRow`, `RepositoryRow`, `SourceDocumentRow`, `SnapshotRow`, `SnapshotSectionRow`, `RequirementSetRow`, `RequirementRow`, `RequirementDecisionRow`, `LlmCallRow`, `WebhookDeliveryRow`, `CheckCacheRow`, `PullRequestCommentRow`, `AnalysisRunRow`, `RunDocumentCheckRow`, `RequirementStatusRow` (two keys that share `requirement_set_id`, so a status names only a requirement of the checked set), `PullRequestMergeRow`, `make_git_sha_check()`, `save_repository_row()` (repository row by host + `external_id` with `ON CONFLICT DO UPDATE` inside its own tenant; shared with the comment store), and `PostgresSnapshotStore` ( document by registered name or by repository + path with `ON CONFLICT DO NOTHING` + `FOR UPDATE`, one partial unique index each; the document's latest version looked up again under that lock and reused only when it is the same file (older bytes again are a new version), next `version_number`, the stored set returned when the same extraction is saved again, ids carried over from the accepted requirements first and then the last stored set, next free number = max(counter, highest used + 1), counter raised; one transaction per save (`save_ingest_rows()`), tried once more after a unique conflict so the stored rows are returned; `load_document_review()`: newest set of a registered name or of a repository path, with snapshot and version, and every decision oldest first; `load_document_version()`: the last set of one version, and the decisions on sets of that version or older (`load_decisions(up_to_version=)`); `make_document_id_query()`: the document's id by name or repository path, also a subquery of the run history; `save_requirement_decisions()`: INSERT of one row per decision under the set's document, in one transaction). Used by the store factory, `alembic/env.py` and the tests (`tests/integration/test_postgres_snapshot_store.py`) |
| `alembic/env.py`, `alembic/versions/0001_*.py` … `0010_*.py` | Migrations: the URL from `config.read_database_url()`, `target_metadata = Base.metadata`; a missing URL and a failed connect (`describe_connect_error()`: database refused, or no answer within the connect timeout) end as one `CommandError`, so the CLI prints one `FAILED:` line without the URL; revision `0001` = the six tables + seed tenant `local`, `downgrade()` drops them; `0002` = table `requirement_decisions`, the set approval columns, CHECK and index of `0001` dropped; `0003` = `llm_calls`, `webhook_deliveries`, `check_cache` (draft §2.10–§2.12); `0004` = `pull_request_comments` (draft §2.14, ADR-0020); `0005` = `analysis_runs`, `run_document_checks`, `requirement_statuses`, `pull_request_merges` (draft §2.7–§2.9, §2.16); `0006` = `status` and `updated_at` of `webhook_deliveries`, old rows filled as `done`, then NOT NULL and a CHECK; `0007` = `jira` in the CHECK lists of `source_documents.kind` and `snapshots.source_kind`; `0008` = `snapshot_sections` (pgvector); `0009` = `call_kind` (default `llm`, CHECK), `text_count` and `token_count_note` of `llm_calls`, the embedding rows deleted on downgrade. `tests/unit/test_postgres_tables.py` compares their offline SQL (CREATE TABLE, then every ALTER TABLE ... CONSTRAINT, ADD COLUMN, SET NOT NULL or DROP COLUMN and every DROP INDEX in order) with the models; on a real database (`tests/integration/conftest.py`: one upgrade per run, a rolled-back transaction per test; in CI a service container) `test_postgres_migrations.py` checks upgrade, schema and downgrade, `test_postgres_constraints.py` every key and check of the six tables |
| `src/prdrift/application/pull_request_lock.py` | `PullRequestLock` protocol (`hold(key)`, a context manager that waits, holds and releases also on an error), `PullRequestLockKey` (tenant, GitHub repository id, PR number), `DocumentLockKey` (tenant, `DocumentKey`; lock text starts with `document:` and names the repository by host id), `SourceLockKey` (tenant, sha256 of the source bytes; lock text starts with `source:`), `LockKey` (any of the three; each gives `make_lock_text()` and `describe()`), `MAX_LOCK_WAIT_SECONDS` (30 minutes) |
| `src/prdrift/adapters/storage/pull_request_locks.py` | `InProcessPullRequestLock` (a `threading.Lock` per PR or document key, `acquire(blocking=False)` first, then `acquire(timeout=...)`), `log_waiting_run()`, `PostgresPullRequestLock` (`engine.connect()` of its own; one short transaction with `pg_try_advisory_lock`, then `SET LOCAL lock_timeout` and `pg_advisory_lock`, so no transaction stays open while held; `release_advisory_lock()` in `finally`, a failed unlock invalidates the connection and the run goes on), `make_advisory_lock_id()` (first 8 bytes of a sha256 of the key's lock text, signed) |
| `src/prdrift/adapters/storage/delivery_status.py` | `DeliveryStatus` (`received`, `done`, `failed`), `FinishedDeliveryStatus`, `STALE_DELIVERY_AFTER` (15 minutes), `DELIVERY_HEARTBEAT` (5 minutes, the refresh of a live run): shared by the file and the table delivery log |
| `src/prdrift/adapters/storage/local_files.py` | snapshots, requirements, `save_source_document()` (created once, never replaced: `write_text_once()`), `remember_delivery()` and `finish_delivery()` (`SeenDelivery` lines with status and time, a line without status = `done`, `is_delivery_claimable()`, one `DELIVERIES_FILE_LOCK`), exact cache; `LocalFileStore` wraps them as the file `SnapshotStore` (plus a bound method for the PRD copies), `FileCheckCache` as the file `CheckCache` (an `OSError` becomes `StorageWriteError`), `FileDeliveryLog` for the webhook route, `FilePullRequestCommentStore` (one JSON file per PR, a damaged file is a logged miss); all refuse any tenant but `local` (`refuse_other_tenant()`); it keeps no documents and no approvals (`keeps_approvals = False`), so `load_document_review()` and `load_document_version()` find none and log that Postgres is needed and `save_requirement_decisions()` raises; every write is atomic, with a temporary file of its own and no newline translation |
| `src/prdrift/application/task_documents.py` | `TrackerTask` (key, summary, ADF description), `TrackerError`, `MissingDoneWhenError`, `JIRA_ISSUE_KEY_PATTERN` + `check_jira_issue_key()`, `make_jira_document_name()` (`jira:{KEY}`), `TaskReader` (the function type Flow D gets), `cut_done_when_text()`, `build_task_snapshot()` (F-05; comments of a card are not read) |
| `src/prdrift/domain/code_chunks.py` | `PullRequestChunk` (a chunk + `has_changed_lines`), `mark_changed_chunks()`, `overlaps_line_ranges()`, `CodeChunk` (path, symbol name with its classes, kind `function` / `method` / `class` / `top_level` / `window`, lines from 1, text), `split_into_lines()` (`

` → `
`, only `
` ends a line), `split_into_line_windows()`, `split_long_chunk()` + `split_long_chunks()`, `trim_blank_lines()`, `has_code_text()` |
| `src/prdrift/domain/task_text.py` | `convert_adf_to_markdown()` (ADF → Markdown, pure, never an error on a node it does not know), `collect_plain_text()`, `find_done_when_sections()` (heading in any case, bold or with a colon) |
| `src/prdrift/adapters/trackers/jira.py` | `JiraClient.read_task()`: one GET of the two fields, Basic auth, 20 s timeout (10 s to connect), `raise_for_error_status()` and `read_task_fields()` turn every failure into one `TrackerError` line; `read_jira_task(settings, key)`: one card with a client of its own (the CLI and Flow D); read only |
| `src/prdrift/adapters/retrieval/sentence_transformers_embedder.py` | `SentenceTransformersEmbedder` (`Embedder`): `PRDRIFT_EMBEDDING_MODEL` (default in `config.py`) on the CPU, loaded once on the first text through `load_sentence_transformer()` (import inside, `EmbeddingsNotInstalledError` without the `embeddings` group; `find_current_revision()` gives the commit hash first, and exactly that one is loaded); distinct texts encoded once as unit vectors, blank texts get zero vectors, E5 models get the `query: ` / `passage: ` prefix of the `text_role`; not called by any flow yet |
| `src/prdrift/application/section_index.py` | `SectionIndex` protocol (`save_sections()`, `find_nearest()`), its models (`EmbeddingModelKey`, `DocumentVersion`, `EmbeddedSection`, `FoundSection`), `check_searchable_vectors()` (sections to store) and `check_search_input()` (question and limit), `search_sections()` (embeds the question; only the embedder's own model and revision; an empty answer is a WARNING to embed the sections again); not called by any flow yet |
| `src/prdrift/adapters/storage/postgres_section_index.py` | `PostgresSectionIndex`: one row per section, model and revision (`ON CONFLICT DO NOTHING`); cosine distance in pgvector, filtered by tenant, snapshot, model and revision |
| `src/prdrift/adapters/retrieval/tree_sitter_chunker.py` | `chunk_source_file()` (the default `CodeChunker`; never raises for any language or text), `DEFINITION_KINDS` (node type → `function` / `method` / `class` per language), `GRAMMAR_LANGUAGES`, `WRAPPER_TYPES`, `load_cached_grammar()` (cached per language, `None` + one WARNING on `CacheMissError`), `download_grammars()`, `find_definitions()`, `find_row_range()` (wrappers and comments above), `group_lines_by_owner()`, `DEFAULT_MAX_CHUNK_CHARACTERS` = 4000; not called by any flow yet |
| `src/prdrift/adapters/retrieval/cloudflare_embedder.py` | `CloudflareEmbedder` (`Embedder`, ADR-0023): bge-m3 on Cloudflare Workers AI, `CLOUDFLARE_MODEL_NAME` / `CLOUDFLARE_MODEL_REVISION`, `MAX_TEXTS_PER_REQUEST` = 100, `MAX_CHARACTERS_PER_REQUEST` = 50,000, `split_into_batches()`, `make_sendable()`, `embed_batch()` (one request), `raise_for_error_status()` (`DAILY_ALLOWANCE_ERROR_CODE` = 3036), `embed_and_count()` (input tokens from `result.meta`, else one per character with `ESTIMATED_TOKENS_NOTE`), `close()` and a with-block; not called by any flow yet |
| `src/prdrift/adapters/retrieval/factory.py` | `make_embedder(text_role)` (the embedder `PRDRIFT_EMBEDDER` names; never a fallback, ADR-0023 point 4), `check_embedder_settings()` (kind and, for `cloudflare`, both keys; run at server start); not called by any flow yet |
| `src/prdrift/adapters/retrieval/in_memory_section_index.py` | `InMemorySectionIndex`: the same port in a dict, for tests and runs without a database |
| `src/prdrift/application/link_pull_request.py` | `find_task_key()`: the Jira key a branch name starts with, only of the `jira:` project (R-17); `find_linked_documents()`: the PRDs a PR belongs to, by changed files and `.prdrift.yml` globs |
| `src/prdrift/application/triggers.py` | `Trigger` (`Enum`: pull request, `/drift check`, a decision command), `decide_trigger()`: whether an event starts a check; `read_decision_command()` gives decision, document name and ids; one switch (`triggers.comment_command`) and one trust rule for both comment commands; every skip logged at INFO |
| `src/prdrift/domain/checklist.py` | `build_checklist()` (approved requirements + `JudgedStatus` items → `Checklist`, sorted by requirement number), `choose_shown_statuses()` + `is_preferred()` (`DECISIVE_STATUSES` first, then newest finish time, higher run id on a tie; ids outside the approved version dropped), `shorten_quote()` (`MAX_QUOTE_CHARACTERS` = 120), `NOT_CHECKED`, `ChecklistStatus`, `Checklist.count_by_status()` in `STATUS_ORDER` (a test keeps it equal to `Status` + `NOT_CHECKED`); called by `application/living_checklist.py` |
| `src/prdrift/domain/checklist_markdown.py` | `render_checklist_markdown()` (CLI), `render_checklist_details()` and `render_checklist_cut_note()` (PR comment), `render_checklist_body()`: header with document, version and counts, one table (REQ-ID, requirement, quote, flags, status, evidence, source = PR, "(not merged)" for an open or abandoned PR, and UTC time); free text through `make_table_cell()`; called by `prdrift checklist` |
| `src/prdrift/application/living_checklist.py` | `load_checklist()`: the version (newest, or `--version N`), its approved list (`list_approved_requirements()` = `RequirementReview.checked`, `None` when nobody decided on any requirement), the latest statuses from `RunHistory`, then `build_checklist()`; `ChecklistError` for an unknown document or version and a numbered version never approved; `build_run_checklist()` for the PR comment (stored statuses + this run's from memory) |
| `src/prdrift/domain/pull_request_comment.py` | `render_secret_filter_notes()` above the sections (`MASKED_SECRETS_NOTE` with the count only, `SECRET_STORES_NOTE` with the skipped paths made safe); footer with the LLM cost and, when the run embedded texts, `embedding_cost` apart; `PULL_REQUEST_COMMENT_MARKER`, `ChecklistSection` and the checklist markers (sections after the document sections, left out of `make_result_fingerprint()`, replaced by their cut notes first when the comment is too long, `is_within_comment_limit()`), `render_pull_request_comment()` (decision message, how many requirements in force were checked, folded "Waiting for the PM": new, reworded with "Why ambiguous" when the new reading is ambiguous (`render_ambiguity_reason()`), lost), `render_section_heading()` (a PRD path, or "Jira card: {KEY}, version N" + `TASK_SOURCE_NOTE`), `render_decision_comment()`, `render_problem_comment()` (with the decision message too), `make_result_fingerprint()` (sha256 without run id and cost via `remove_run_details()`, ADR-0020), `cut_to_comment_limit()` (cut point counted without run id and cost) and the escaping helpers |
| `tests/unit/test_github_client.py` | `GitHubClient` through `httpx.MockTransport` with GitHub-shaped JSON from `tests/fixtures/github/`: diff + files, `per_page=100` and pagination stops (short page, empty page, 3000), 406, 401/404 without the token, rate limit (reset time, retry-after first, bare 429, message), 403 permissions, 5xx, timeout, network error, publish: stored id with the same fingerprint (one PATCH, no list, also with 3001 comments), changed fingerprint (minimize + POST), failed minimize (GraphQL errors, 403 → PATCH + WARNING), stored id gone (404 → search; with a changed result no minimize WARNING), newest own comment, 3000/3001 comments without a stored id publish nothing and 2999 get a new comment, another user's marker; `get_file_text()`: path and ref, byte order mark, 404 → None, 1 MB limit, not UTF-8 |
| `src/prdrift/application/accounting.py` | `ask_with_accounting()` (`ledger=` and `run_entries=` required: forgetting one is a `TypeError`), `AccountedEmbedder` (the embedder of one run; `write_ledger_entry()` = one `embedding` entry per run, ADR-0023 point 8), `choose_entries_of_kind()`, `summarize_embedding_cost()`, `CallKind`, `LedgerEntry` (`call_kind`, `text_count`, `token_count_note`; old lines read as `llm`), `Ledger` protocol (`append_entry`, `sum_by_model`), `JsonLinesLedger` (`data/ledger.jsonl`), `new_run_id()`, `iterate_ledger_entries()` (a generator), `read_ledger()`, `sum_ledger_entries()` → `LedgerTotals` (also of one run's `run_entries`, for the footer, CLI and API), `sum_entries_by_model()` (per call kind, provider and model) |
| `src/prdrift/domain/cost.py` | Prices per million tokens (Anthropic; Ollama cloud models `gemma4:cloud`, `gpt-oss:20b-cloud`), `FREE_PROVIDERS` (groq, cloudflare), `is_free_call()` (a free provider or a local Ollama model; an Ollama cloud model is paid), `compute_cost_usd()`, `compute_embedding_cost_usd()` (0.0 for the `local` embedder), `EmbeddingCost` + `format_embedding_cost()`, `format_cost()` ("cost $…", "cost n/a (free provider)" or "cost unknown", decided by provider and model; the CLI and the PR comment footer both use it) |
| `src/prdrift/domain/models.py` | All data shapes; the model's schema is `ExtractedRequirement`, so `req_id`, `quote_key` and `anchor_id` (filled by our code) are hidden from it; `REQ_ID_PATTERN` = `REQ-` + three or more ASCII digits, the same as the database CHECK |
| `src/prdrift/domain/requirements.py` | `normalise_quote()` (whitespace, case, typography, paired Markdown marks; shared by the quote key and grounding), `collapse_whitespace()`, `make_quote_key()`, `assign_requirement_ids()`, `validate_stored_requirement()`, `carry_over_requirement_ids()`, `choose_previous_requirements()` (accepted ids first, each id once), `make_content_hash()` (what a decision follows) |
| `src/prdrift/domain/status_rules.py` | `replace_model_not_in_this_pr()`: a model answer `NOT_IN_THIS_PR` becomes `MISSING` with the reason prefix `MODEL_NOT_IN_THIS_PR_REASON_PREFIX` (starts with `gate: `), `diff_quote` dropped; idempotent; called by `apply_status_gate()` and on a check-cache hit in `ingest_webhook.py` (ADR-0024: only a person sets `NOT_IN_THIS_PR`) |
| `src/prdrift/domain/requirement_review.py` | `review_requirements()`: the newest requirements as accepted, new, new readings and lost, from the decisions; a decision stays in force while its quote is in the PRD (ADR-0018); `find_latest_decisions()` |
| `tests/unit/test_*.py` | One test file per module above; no test calls a real model |
| `tests/conftest.py` | two autouse fixtures: `config.DATA_DIR` (the CLI's data and ledger paths) points into each test's `tmp_path`; the API settings cache and `app.dependency_overrides` are cleared around every test |
| `tests/unit/test_architecture_rules.py` | rule 5: only `accounting.py` calls `ask_for_json`; rule 4: no `yaml.load` and its unsafe relatives in `src/`; API endpoint modules do not import `config` (all checked with `ast`) |
| `tests/integration/test_postgres_records.py` | the three tables at work: a repeated delivery is a duplicate after a new engine (a restart), the delivery states (fresh and stale `received`, `done`, `failed`, a stale row claimed by exactly one of two threads), 30-day clean-up, cache round trip, other tenant, upsert, `last_used_at`, damaged entry, a cache hit on the webhook path makes 0 LLM calls and 0 rows, a failed row write is logged and the run goes on, `import-ledger` totals equal the file's, a second import adds nothing, batches, refused run ids; our PR comments: round trip with the repository row created, upsert, rename, other tenant, CHECK on the fingerprint |
| `tests/integration/test_postgres_run_history.py` | the run history on the webhook path with every store in the database: a published run keeps its statuses with the diff quote and the cost of its `llm_calls` rows, a cache hit has `from_cache` and no LLM call, a failed run has its `error_type` and no document checks, no history row holds the diff, a merged PR gets one row also when sent twice, a PRD named twice in the config gives one document check, a status of a requirement outside the checked set is left out and logged |
| `tests/integration/test_postgres_checklist.py` | the reads behind `prdrift checklist`: latest decisive and latest other status per requirement across PRs, a later `CONTRADICTED`, the higher run id on the same finish time, a run that was not published, merged and not merged PRs (the same PR number in another repository does not count), versions up to N, another document, one SELECT for many requirements and runs (counted with a cursor event), decisions up to a version, `load_checklist()` end to end |
| `tests/integration/test_postgres_tenant_isolation.py` | NFR-8 until Row-Level Security (M7): tenant `other` stores the same document name, file and diff through every Postgres store; every public method called for `local` returns none of its rows (snapshot store, decisions, ledger totals and import, check cache with the same key, PR comments, run history, merges, the latest statuses of the same document, a document version), the same PR number takes two advisory locks, delivery ids stay global on purpose (§2.11), and a row of `other` pointing to a parent of `local` is refused by its composite key (decisions, runs, document checks, statuses, comments, merges, deliveries) |
| `tests/integration/test_postgres_pull_request_lock.py` | the advisory lock in a real database: a second run of one PR waits, the holder is `idle` (no open transaction), released after an error, a wait over the limit fails and leaves `lock_timeout` at 0 on the pooled connection, two parallel webhook runs make 2 LLM calls (extraction + check) and one comment, a dropped holder connection ends the run without an error, a waiting run logs it |
| `tests/unit/test_pull_request_lock.py` | the in-process lock: wait (and its log line), no log without a wait, another PR does not wait, release after an error, wait over the limit, a stable signed 64-bit advisory lock id per tenant, repository and PR |
| `tests/unit/test_cli.py` | `prdrift ingest` (also `--jira` against a fake Jira: only the "Done when" section, the AI-extracted line, no section → exit 1 with no LLM call, 401 / 404 / timeout as one line without the token, usage errors) / `approve` / `checklist` (stdout, `--out` as UTF-8, `--version`, unknown name or version and never approved → exit 1, files or a bad version → exit 2, Hebrew on a cp1252 console) / `check` / `ledger` / `import-ledger` / `config` through `cli.main()` with a fake client and a temporary `DATA_DIR`; exit codes 0, 1, 2 |
| `tests/unit/test_task_text.py`, `test_task_documents.py`, `test_jira_client.py` | ADF marks, nested and numbered lists, code blocks, unknown and broken nodes, Hebrew and Cyrillic text, empty description; the section cut (last section, two sections, code block, any case); the Jira adapter through `httpx.MockTransport` (path, fields, Basic auth, every error status, timeout, network error, not JSON, no fields, a bad key sends nothing, the token in no message or log) |
| `tests/unit/test_api.py` | `/health` and `/v1/checks` through FastAPI's `TestClient` with a fake client: 200, 422 (incl. size limits, duplicate `req_id`), 502, 503, 504, 500 without the error text; a sent `quote_key` is replaced by the server's; startup fails on a bad provider or timeout |
| `tests/unit/test_pull_request_jira_card.py` | Flow D with a fake `TaskReader`: a branch key checks the card only (the `prd:` entry not read, only "Done when" in the extraction prompt), `jira:{KEY}` with its version, `/drift approve` of the branch's card stored and checked, another card refused, approve before the first read, no `jira:` → no Jira call, branches without a key of the project, a config with only `jira:`, card not found / no "Done when" / no Jira login → problem comment with no LLM call, an unchanged card not extracted again; `tests/integration/test_webhook_decisions_postgres.py` adds a card changed between two pushes (version 2, approvals kept by quote) |
| `tests/unit/test_process_pull_request_event.py` | Flow D with fakes: full path, cache hit and miss, no link, draft, errors publish nothing, broken config, missing PRD, large diff, two parallel deliveries of one head (one paid check, one comment), a push during the check or an old-head problem comment publishes nothing, a failed run frees the lock, a wait over the lock limit publishes nothing, the stored comment goes to the next run, a new head stores the new comment, a failed comment save is a warning; run records: published (commits, cost, trigger, delivery id, diff hash not the diff), failed with its error type, problem comment, skipped, comment command, none for an event that asks for no check, a lost record is a warning |
| `tests/fakes.py` | `FakeLLMClient`: a fixed JSON answer or a given error, set tokens, counts calls, keeps prompts; `FakeGitHubClient`: DiffSource, Publisher and file reader in one object, files keyed by path and commit; `make_requirement()`: a `Requirement` with its `quote_key` made from the quote |
