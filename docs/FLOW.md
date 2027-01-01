# PRDrift — current flow (as built)

What the code does today. `ARCHITECTURE.md` is the target; this file is the present.

How to read it: every flow has a small diagram of the main path in plain words. Under it, folded, are the
cases that go another way and the code behind each step.

**Rule for changes.** A file in `src/`, `prompts/`, `evals/`, `experiments/` or `scripts/` added, removed,
renamed or rewired → update the tables here in the same change, and the diagram only when the main path
changes. A diagram has at most 12 boxes, one action in each, no function names and no errors. It uses only
plain boxes `[...]` and rounded boxes `([...])` for a start or an end, no diamonds, subgraphs or cylinders,
and its node ids carry a prefix of their own (some Markdown viewers draw all diagrams of a file on one page
and silently drop one when they clash).

**State:** 2026-12-31. Everything below is built. What is planned: `ARCHITECTURE.md` §4 and §10. What
changed and when: the git history and [`releases/`](releases/).

## The whole picture

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    o_doc(["PRD in Word or Markdown,<br/>or a Jira card"]) --> o_extract["A model extracts<br/>the requirements"]
    o_extract --> o_approve["A person accepts<br/>or rejects each one"]
    o_approve --> o_check["A model checks<br/>each requirement"]
    o_pr(["Pull request<br/>on GitHub"]) --> o_diff["Get the changes,<br/>drop noise"]
    o_diff --> o_secrets["Mask secrets"]
    o_secrets --> o_check
    o_secrets -->|"very large PR"| o_search["Find the code of<br/>each requirement"]
    o_search --> o_check
    o_check --> o_gate["Code verifies<br/>every quote"]
    o_gate --> o_comment(["One comment<br/>in the pull request"])
```

| Part | Where to read more |
|---|---|
| The document and its requirements | [Flow A](#flow-a--ingest-a-document-ingest_documentpy) |
| The check of one change | [Flow B](#flow-b--check-a-pr-diff-check_prpy) |
| A change from a local repository | [Flow C](#flow-c--read-a-pr-diff-from-git-local_gitpy) |
| The whole way of a pull request | [Flow D](#flow-d--webhook) |
| The search in a very large pull request | [Code search](#code-search-in-a-large-pull-request) |
| Every call of a model, and its price | [Accounting](#accounting-every-llm-call) |

## Entry point — `prdrift` (`entrypoints/cli.py`)

`main()` checks the arguments, runs one command and turns an expected error into one line.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart LR
    e_user(["prdrift {command}"]) --> e_parse["Check the<br/>arguments"]
    e_parse -->|"ingest"| e_ingest["Store a document<br/>and its requirements"]
    e_parse -->|"approve, reject"| e_decide["Decide on<br/>requirements"]
    e_parse -->|"check"| e_check["Check a change<br/>against a PRD"]
    e_parse -->|"checklist"| e_list["Print the<br/>living checklist"]
    e_parse -->|"ledger, import-ledger"| e_ledger["Sum or move<br/>the ledger"]
    e_parse -->|"config"| e_config["Show the<br/>repository settings"]
```

<details>
<summary>When it goes another way (15 cases)</summary>

| At | When | What happens |
|---|---|---|
| Check the arguments | wrong command line, missing file, `--repo` without `--base` / `--head` | exit 2, usage on stderr |
| Check the arguments | `--name` blank, padded or over 200 characters, or `--name` with `PRDRIFT_STORAGE`=files | exit 2, usage on stderr |
| Check the arguments | ingest `--jira` with a file or `--name`, a bad key, or `PRDRIFT_STORAGE`=files; ingest with neither | exit 2, usage on stderr |
| ingest --jira | `TrackerError` (401, 404, timeout), `MissingDoneWhenError`, Jira not set up: no LLM call | exit 1, one line on stderr; traceback only with `PRDRIFT_SHOW_TRACEBACK`=1 |
| Check the arguments | approve or reject with `PRDRIFT_STORAGE`=files, reject without ids | exit 2, usage on stderr |
| approve or reject by id | unknown id (`DecisionError`), unknown name | exit 1, one line on stderr; traceback only with `PRDRIFT_SHOW_TRACEBACK`=1 |
| approve, one question each | unknown name (`ValueError`), database down | exit 1, one line on stderr; traceback only with `PRDRIFT_SHOW_TRACEBACK`=1 |
| Check the arguments | checklist with `PRDRIFT_STORAGE`=files, `--version` not a number from 1 | exit 2, usage on stderr |
| checklist | unknown name or version, version never approved, `--out` not writable (`ChecklistError`), database down | exit 1, one line on stderr; traceback only with `PRDRIFT_SHOW_TRACEBACK`=1 |
| Check the arguments | import-ledger with `PRDRIFT_STORAGE`=files | exit 2, usage on stderr |
| config | `RepositoryConfigError` | exit 1, stderr: file + line, or one line per broken field |
| check | `GitCommandError`, LLMResponseError, LLMProviderError, `ValidationError`, `ValueError` | exit 1, one line on stderr; traceback only with `PRDRIFT_SHOW_TRACEBACK`=1 |
| ingest | same errors | exit 1, one line on stderr; traceback only with `PRDRIFT_SHOW_TRACEBACK`=1 |
| check | LLMTimeoutError | exit 1: `provider/model` did not answer in N s; try again later or use `--provider`: ready providers (key set) with another model, `factory.list_ready_providers()` |
| ingest | LLMTimeoutError | exit 1: `provider/model` did not answer in N s; try again later or use `--provider`: ready providers (key set) with another model, `factory.list_ready_providers()` |

</details>

<details>
<summary>The code behind each step</summary>

| Step | Code and details | Next, when |
|---|---|---|
| **Check the arguments** | uv run prdrift ingest, approve, checklist, check, ledger, import-ledger or config · `entrypoints/cli.py` `main()` argparse + `check_arguments()` | ingest {prd} [`--name` {name}] → ingest<br>ingest `--jira` {KEY} → ingest --jira<br>approve {name} [`--all`] → approve, one question each<br>approve {name} REQ-..., reject {name} REQ-... [`--reason`] → approve or reject by id<br>checklist {name} [`--version` N] [`--out` FILE] → checklist<br>check {prd} `--diff` FILE, or `--repo` `--base` `--head` → check<br>ledger → ledger<br>import-ledger → import-ledger<br>config `--file` PATH (default `.prdrift.yml`) → config |
| **ingest** | `run_ingest()`: `choose_document_name()`: `--name`, or else the file name; Flow A; `UNGROUNDED_NOTE` when a quote is not in the document | — |
| **ingest --jira** | `run_ingest()` → `ingest_jira_card()`: `config.read_jira_settings()`, `adapters/trackers/jira.py` `JiraClient.read_task()`, `task_documents.py` `build_task_snapshot()`, `ingest_snapshot()` as 'jira:{KEY}': Flow A; stdout ends with the 'AI-extracted from task text' line | — |
| **approve, one question each** | `run_approve()`: `SnapshotStore.load_document_review`(`DocumentKey(name)`), `review_requirements()`: counts, accepted with `--all`, lost, without a quote in the PRD; one question per waiting requirement: accept, not a requirement, skip, accept all, quit; `save_requirement_decisions`(newest set, user, 'cli'); no console: nothing decided | — |
| **approve or reject by id** | `decide_by_ids()`: `DecisionCommand`, `requirement_decisions.py` `choose_decided_requirements()` and `describe_decision()`, the same rules as the PR commands (accepting one without a quote in the PRD: refused); `save_requirement_decisions`(user, 'cli') | — |
| **check** | `run_check()`: diff first (Flow C or file), then Flow A (cached), `separate_ungrounded()`: those without a quote in the PRD are printed as not checked (none left: exit 1), then Flow B with a new `run_id` · `accounting.py` `sum_ledger_entries(run_entries)` the check's entries in memory, also when the ledger write failed; first line says requirements new or reused | — |
| **checklist** | `run_checklist()`: `living_checklist.py` `load_checklist()`: `SnapshotStore.load_document_review()` or `load_document_version(N)`, `review_requirements()`.checked = approved list, `PostgresRunHistory.load_latest_statuses()` (one SELECT), `build_checklist()`; `checklist_markdown.py` `render_checklist_markdown()` | stdout, or `--out` written as UTF-8 → Success |
| **ledger** | `run_ledger()`: `make_ledger(PRDRIFT_STORAGE)` `.sum_by_model`(tenant); empty ledger: 'ledger is empty' · file: `sum_entries_by_model()` → `sum_ledger_entries()`; table: one GROUP BY, median by `percentile_cont`; per provider + model: calls, failed, tokens, $, median s | — |
| **import-ledger** | `run_import_ledger()`: `iterate_ledger_entries(data/ledger.jsonl)`, a generator; `PostgresLedger.import_entries()`: 500 lines per transaction, lines already in `llm_calls` skipped, run id not a UUID or input hash not a sha256 refused; no file: 'nothing to import' | — |
| **config** | `run_config()`: `config.load_repository_config()` no file or empty file → defaults; max 64 KB; events: no aliases, at most 10 levels; compose: no duplicate keys; then `safe_load`, unknown fields fail · stdout: settings as YAML, defaults filled in; exit 0 | valid |
| **Success** | stdout: results; exit 0 | — |

</details>

<details>
<summary>Notes</summary>

`pyproject.toml` `[project.scripts]` maps `prdrift` to `cli.main()`. It configures logging once,
parses the command line and turns expected errors into one stderr line (a broken `.prdrift.yml`
gives one line per problem).

</details>

## Entry point — HTTP API (`entrypoints/api/`)

A FastAPI app with three routes. It has no login yet, so it runs on 127.0.0.1 only; the webhook route is signed.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart LR
    h_client(["HTTP request"]) -->|"GET /health"| h_health(["Status and version"])
    h_client -->|"POST /v1/checks"| h_valid["Check the body<br/>and its size"]
    h_valid --> h_run["Check the diff<br/>(Flow B)"]
    h_run --> h_ok(["Statuses, tokens<br/>and cost"])
    h_client -->|"POST /v1/webhooks/github"| h_sign["Check the size<br/>and the signature"]
    h_sign --> h_event["Is it an event<br/>PRDrift reacts to?"]
    h_event -->|"yes"| h_flow(["Flow D"])
    h_event -->|"no"| h_ignored(["202 ignored"])
```

<details>
<summary>When it goes another way (13 cases)</summary>

| At | When | What happens |
|---|---|---|
| Webhook: size and signature | no secret | 503 'webhook is not configured' |
| Webhook: size and signature | over 2 MB | 413, warning in the log with the delivery id |
| Webhook: size and signature | missing or wrong | 401 'invalid signature' |
| Webhook: read the event | no | 400 |
| Webhook: read the event | X-GitHub-Event: ping | 202 pong |
| Webhook: read the event | fields we use are missing | 400 |
| Webhook: read the event | other event | 202 ignored + reason |
| Webhook: read the event | PR action not opened, synchronize, reopened, `ready_for_review`; comment action not created; comment not on a PR or not a PRDrift command | 202 ignored + reason |
| Check the body | bad body, too large, duplicate `req_id` or unknown provider | 422 with the field errors (allowed provider names) |
| Check the body | provider not in `list_ready_providers()`: no API key on this server | 503 'provider X is not configured on this server' + `run_id` |
| Check the diff | LLMTimeoutError | 504 + `run_id` |
| Check the diff | LLMResponseError, LLMProviderError, answer breaks `CheckResult` | 502 with our own reason (`describe_llm_failure()`) + `run_id`; the provider's text only in the log |
| Check the diff | anything else | 500 'internal error, see the server log' + `run_id`; full error only in the log |

</details>

<details>
<summary>The code behind each step</summary>

| Step | Code and details | Next, when |
|---|---|---|
| **Request** | HTTP client | GET /health → GET /health<br>POST `/v1/webhooks/github` → Webhook: size and signature<br>POST `/v1/checks` → Check the body |
| **GET /health** | 200: status ok + package version | — |
| **Webhook: size and signature** | `webhooks.py` `receive_github_webhook()`: `settings.github_webhook_secret` set? (`PRDRIFT_GITHUB_WEBHOOK_SECRET`, via Depends) · `read_body_within_limit()`: in chunks, max 2 MB · `ingest_webhook.py` `verify_github_signature()`: X-Hub-Signature-256 = sha256 HMAC of the raw body, `hmac.compare_digest`, never raises | — |
| **Webhook: read the event** | `json.loads()`: a JSON object? · `PullRequestEvent` / `IssueCommentEvent` (pydantic, extra fields ignored) | `pull_request` or `issue_comment` |
| **Webhook: go on** | checked event: see Flow D | — |
| **Check the body** | `CheckRequest` (pydantic): 1-300 `RequirementInput` (no `quote_key`; text, quote, reason length limits; 100 000 chars in all), diff 1-200 000 chars, provider in `DEFAULT_MODELS` or null, `req_id` unique | — |
| **Check the diff** | `checks.py` `create_check()`: new `run_id`, `to_requirement()`: `quote_key` computed on the server (a sent one is ignored), factory from `Depends(get_llm_client_factory)` (provider or `settings.llm_provider`), ledger from `Depends(get_ledger)`, `check_pr()`: Flow B · `accounting.py` `sum_ledger_entries(run_entries)` the check's entries in memory | — |
| **Answer** | 200 `CheckResponse`: `run_id`, statuses, undocumented behaviour, tokens, `cost_usd` (null cost: free provider or no token counts) | — |

</details>

<details>
<summary>Notes</summary>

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
Without the PRD text this route cannot find ungrounded requirements: the caller leaves them out.
At startup, `lifespan()` builds the default client once (`make_llm_client(get_settings().llm_provider)`,
that is `PRDRIFT_LLM_PROVIDER`): an unknown provider, a bad timeout or a missing key for the default
provider stops the server before the first request. There is no authentication until PRD F-27 (M7): run on 127.0.0.1 only. The webhook route is
signed instead: `application/ingest_webhook.py` holds `verify_github_signature()` and the check
itself, and `application/webhook_events.py` the payload models, because the planned Lambda ingress
will reuse them. It answers 202 to every delivery it does not act on, because GitHub counts any
other code as a failed delivery.

</details>

## Flow A — ingest a document (`ingest_document.py`)

Document → snapshot → requirements. Each step is done once per version: a repeat makes no model call.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    a_file(["Word or Markdown file"]) --> a_wait["Wait: one ingest of a<br/>document at a time"]
    a_card(["Jira card"]) --> a_cut["Take only its<br/>'Done when' section"]
    a_cut --> a_wait
    a_wait --> a_known["Snapshot of the same<br/>bytes stored?"]
    a_known -->|"no"| a_convert["Convert to a snapshot:<br/>Markdown with anchors"]
    a_known -->|"yes"| a_stored["Requirements for this snapshot,<br/>prompt and model stored?"]
    a_convert --> a_stored
    a_stored -->|"no"| a_ask["A model extracts them,<br/>code gives the IDs"]
    a_stored -->|"yes, no model call"| a_quotes["Check that every quote<br/>is in the document"]
    a_ask --> a_quotes
    a_quotes --> a_saved(["Save; known requirements<br/>keep their IDs"])
```

<details>
<summary>When it goes another way (2 cases)</summary>

| At | When | What happens |
|---|---|---|
| Start with a Jira card | no or empty 'Done when' | `MissingDoneWhenError`: no LLM call |
| Start with a file | bad suffix | `ValueError`: allowed .docx, `.md` |

</details>

<details>
<summary>The code behind each step</summary>

| Step | Code and details | Next, when |
|---|---|---|
| **Start with a file** | prdrift ingest {file} [`--name`], `run_check()` before every check, or a prd: entry of the webhook · entrypoints: `adapters/storage/factory.py` `make_snapshot_store()`, `make_ledger()` `PRDRIFT_STORAGE`=files: `LocalFileStore` + `JsonLinesLedger`, postgres: `PostgresSnapshotStore` + `PostgresLedger`; `adapters/documents/snapshot_readers.py` `SNAPSHOT_READERS` · `application/ingest_document.py` `ingest_document`(document, `snapshot_store`, `snapshot_readers`, `tenant_id`, `ingest_lock`) `DocumentKey`: a name, or a repository path with its `RepositoryKey` | — |
| **Start with a Jira card** | prdrift ingest `--jira` {KEY} · `adapters/trackers/jira.py` `JiraClient.read_task()`: GET `/rest/api/3/issue/{KEY}`?fields=summary,description · `application/task_documents.py` `build_task_snapshot()`: `domain/task_text.py` `convert_adf_to_markdown()`, `find_done_when_sections()`; first section only, `source_kind` jira · `ingest_document.py` `ingest_snapshot`(document 'jira:{KEY}') | — |
| **One ingest at a time** | `ingest_lock.hold`(`DocumentLockKey`(tenant, document)), then inside it `ingest_lock.hold`(`SourceLockKey`(tenant, source hash)): a second ingest of the document or of the same bytes waits here, then finds the stored rows (webhook: `WebhookStorage.pull_request_lock`; CLI: `make_pull_request_lock()`) | file: sha256 of file bytes; card: `snapshot.source_hash`; then `build_ingest_result()` → Known snapshot? |
| **Known snapshot?** | `domain/snapshot.py` `compute_sha256()` · Stored snapshot? `SnapshotStore` `find_snapshot_by_source_hash()` | yes, from any document of the tenant: reuse, with this file's name → Known requirements?<br>no: .docx → Convert to a snapshot<br>no: `.md` → Convert to a snapshot<br>no, a card: the snapshot built above → Known requirements? |
| **Convert to a snapshot** | `adapters/documents/docx_reader.py` `read_docx_snapshot()` · `adapters/documents/markdown_reader.py` `read_markdown_snapshot()`: anchors from `domain/snapshot.py` `build_markdown_anchors()` | — |
| **Known requirements?** | Stored requirements? `SnapshotStore` `load_requirements()` `ExtractionKey`: `content_hash` + prompt + provider + model · `domain/requirements.py` `validate_stored_requirement()` `quote_key` computed again from the quote | yes: 0 LLM calls → Check the quotes<br>each item<br>no → Extract and give IDs |
| **Extract and give IDs** | `application/extract_requirements.py` `extract_requirements()` · `application/prompt_loader.py` `prompts/extract_requirements/v5.md` · `application/accounting.py` `ask_with_accounting()` `ExtractionResult` of `ExtractedRequirement`, no IDs, a phase below 1 becomes 1; see Accounting · `domain/requirements.py` `assign_requirement_ids()` REQ-001… in answer order + `quote_key` = sha256(`normalise_quote(quote)`); same quote twice: both kept, WARNING | — |
| **Check the quotes** | Anchors and grounding, every run · `domain/snapshot.py` `find_anchor_for_quote()` · `domain/grounding.py` `find_ungrounded_ids()` same `normalise_quote()` as the key | every run → Save |
| **Save** | `SnapshotStore` `save_ingest_result(document)`: the snapshot and the `RequirementSet` (run id only for a new extraction), each unless the document has it; returns the stored requirements, then `find_ungrounded_ids()` on them · `data/snapshots/{content_hash}/snapshot.json`, `snapshot.md`, `requirements/{prompt}__{provider}__{model}.json` · repositories (by host + `external_id`, own tenant only), `source_documents` (name, or repository + path; FOR UPDATE), snapshots (next version), `requirement_sets`, requirements: ids carried over by `carry_over_requirement_ids()` from the accepted requirements first, then the rejected ones, then the last stored set, counter raised | files: no documents, the name is not stored<br>postgres, one transaction |
| **Result** | `IngestResult`: one line per requirement + reuse summary | — |

</details>

<details>
<summary>Notes</summary>

Document → snapshot → requirements, each step done once per version (0 LLM calls on a repeat).

</details>

## Flow B — check a PR diff (`check_pr.py`)

The model's answer is never shown as it is: code checks it first (PRD F-09).

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    b_in(["Accepted requirements<br/>and the diff"]) --> b_mask["Mask secrets"]
    b_mask --> b_fill["Fill the<br/>prompt"]
    b_fill --> b_ask["Ask the model"]
    b_ask --> b_quote["Is every quote<br/>really there?"]
    b_quote -->|"no"| b_decide(["NEEDS_DECISION"])
    b_quote -->|"yes"| b_rules["Take back the statuses<br/>a model may not set"]
    b_rules --> b_out(["One status per requirement,<br/>and extra behaviour"])
```

<details>
<summary>When it goes another way (1 cases)</summary>

| At | When | What happens |
|---|---|---|
| Check the quotes | problem | `NEEDS_DECISION`, reason 'gate: ...', `diff_quote` dropped; unknown ids dropped |

</details>

<details>
<summary>The code behind each step</summary>

| Step | Code and details | Next, when |
|---|---|---|
| **Input** | `run_check()`: requirements from Flow A with their quote in the PRD, diff, `run_id` · `application/check_pr.py` `check_pr()` | — |
| **Mask secrets** | `domain/secret_filter.py` `filter_diff()` secret-store file sections dropped, secret values → [REDACTED:{kind}]; counts logged | — |
| **Fill the prompt** | `format_requirements_for_prompt()` text + verbatim PRD quote per requirement · `application/prompt_loader.py` `fill_prompt()` `prompts/check_pr/v4.md` (v5 for one requirement on retrieved code, Flow D); requirements and diff through `neutralise_closing_tag()` | — |
| **Ask the model** | `application/accounting.py` `ask_with_accounting()` `CheckResult`; see Accounting | — |
| **Check the quotes** | `check_pr.py` `apply_status_gate()` · `domain/grounding.py` `find_status_problems()` no status, duplicate, unknown id, DONE quote not in the code after the change, CONTRADICTED quote not in the diff; compared with the filtered diff via `normalise_quote()`; a multi-line quote may skip lines or use ...: its lines in order inside one file | — |
| **Statuses a model may not set** | `domain/status_rules.py` `replace_model_not_in_this_pr()`, `replace_model_not_verified()` model `NOT_VERIFIED` → MISSING too (only the code sets it); model `NOT_IN_THIS_PR` → MISSING, reason 'gate: the model answered `NOT_IN_THIS_PR`, which only a person (PM or lead) sets: ...', `diff_quote` dropped; also run on a cache hit | — |
| **Result** | one status per requirement, in PRD order, + undocumented behaviour | — |

</details>

<details>
<summary>Notes</summary>

`prdrift check` passes the requirements from Flow A (stored, never re-extracted per PR) and the
diff. The model's answer is never shown as is: the gate checks it first (PRD F-09).

</details>

## Flow C — read a PR diff from git (`local_git.py`)

For `prdrift check --repo`: git gives the same changes that GitHub would show for the branch.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart LR
    c_refs(["Base and head<br/>branch"]) --> c_base["Find the commit where<br/>the branch started"]
    c_base --> c_diff["Compare it with the<br/>head of the branch"]
    c_diff --> c_change(["Changed files<br/>and the diff"])
```

<details>
<summary>When it goes another way (2 cases)</summary>

| At | When | What happens |
|---|---|---|
| Input | empty or starts with '-' | `InvalidRefError`, no git command runs |
| Find the start of the branch | git fails or is missing | `GitCommandError` with git's message |

</details>

<details>
<summary>The code behind each step</summary>

| Step | Code and details | Next, when |
|---|---|---|
| **Input** | prdrift check `--repo`, or debug: python -m `prdrift.adapters.vcs.local_git` · `adapters/vcs/local_git.py` `get_code_change()` | no `GIT_*` env, fixed -c settings → Find the start of the branch |
| **Find the start of the branch** | `run_git`: merge-base {base} {head} | — |
| **Compare** | `run_git`: rev-parse {head} · `run_git`: diff `--no-color` `--no-ext-diff` `--no-textconv` `{merge_base}` {head} · `run_git`: diff `--name-only` `{merge_base}` {head} | — |
| **Result** | `domain/models.py` `CodeChange`: both refs, `head_sha`, `changed_files`, diff · head sha, changed files, then the diff | — |
| **Read one file at a commit** | `read_file_at_commit`(repo, sha, path) `HeadFileReader` of a local branch: `scripts/select_pull_request_code.py`, `experiments/pull_request_chunk_timing.py` · file text or None | `run_git`: show {sha}:{path}; `GitCommandError`: None |

</details>

<details>
<summary>Notes</summary>

`prdrift check --repo PATH --base REF --head REF` calls `get_code_change()` and passes its `diff` to
`check_pr()`. The module's own `main()` stays as a debug tool that prints the raw diff.

</details>

## Flow D — webhook

Files: `entrypoints/api/webhooks.py`, `application/ingest_webhook.py` (PRD F-06, F-12, F-14). The way of a
pull request, in three parts. The route answers GitHub at once; the check runs after the answer.

### D1. Take the event

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    da_event(["Signed event<br/>from GitHub"]) -->|"pull request merged"| da_merge(["Record the merge,<br/>no check"])
    da_event -->|"new code or<br/>a command"| da_claim["Seen this<br/>delivery before?"]
    da_claim -->|"yes"| da_dup(["202 duplicate"])
    da_claim -->|"no"| da_accept(["202 accepted"])
    da_accept --> da_run["Run D2 and D3 in the background,<br/>one run per pull request at a time"]
    da_run --> da_done(["Delivery marked<br/>done or failed"])
```

### D2. Prepare the check

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    db_start(["Background run"]) --> db_config["Read .prdrift.yml<br/>from the base branch"]
    db_config --> db_trigger["Should this event<br/>start a check?"]
    db_trigger -->|"no"| db_stop(["Nothing is published"])
    db_trigger -->|"approve or reject"| db_decide["Store the decision"]
    db_trigger -->|"check"| db_diff["Get the changes, drop noise<br/>and ignored paths"]
    db_decide --> db_diff
    db_diff --> db_card["Does the branch name<br/>a Jira card?"]
    db_card -->|"yes: the card only"| db_secret["Mask secrets"]
    db_card -->|"no: documents linked<br/>by the changed files"| db_secret
    db_secret --> db_load["Load the documents; read the card<br/>or a new PRD version (Flow A)"]
    db_load --> db_force(["Requirements in force:<br/>accepted ones"])
```

### D3. Check and publish

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    dc_in(["Requirements in force<br/>and the changes"]) --> dc_cache["Was the same check<br/>made before?"]
    dc_cache -->|"yes, no model call"| dc_unread["MISSING becomes NOT_VERIFIED when<br/>an unread file may hold the code"]
    dc_cache -->|"no"| dc_check["Check (Flow B); in a very large PR<br/>each requirement on the code found for it"]
    dc_check --> dc_unread
    dc_unread --> dc_write["Write the comment"]
    dc_write --> dc_head["Is the checked commit<br/>still the newest?"]
    dc_head -->|"no"| dc_stale(["Publish nothing: the run<br/>of the new commit will"])
    dc_head -->|"yes"| dc_publish["Update our comment, or fold it<br/>and add a new one"]
    dc_publish --> dc_save(["Save the run<br/>to the history"])
```

<details>
<summary>When it goes another way (36 cases)</summary>

| At | When | What happens |
|---|---|---|
| D1. Record a merge | closed without a merge, or file storage | 202 ignored with the reason |
| D1. Record a merge | merged without `merged_at` or `merge_commit_sha` | 400 |
| D1. Record a merge | `StorageWriteError` | 503 'storage is not available', delivery not recorded |
| D1. Event | no `PRDRIFT_GITHUB_TOKEN` | 503, delivery not recorded |
| D1. Event | X-GitHub-Delivery missing or over 100 characters | 400 |
| D1. Claim the delivery | 'done', or 'received' less than 15 minutes ago | 202 duplicate, nothing runs |
| D1. Claim the delivery | database not available (SQLAlchemyError), delivery file unusable (`StorageWriteError`) | 503 'storage is not available', delivery not recorded |
| D1. Background run | a client cannot be built | ERROR log with delivery id and run id |
| D1. One run per PR | waited over 30 minutes | ERROR log with run id, repository and PR number; no result published; after a decision command: `publish_decision_answer()`, still under the lock (not when the wait for the lock runs out) |
| D2. Start a check? | draft, comment that is not the command, author without access | INFO log, nothing published |
| D2. Read the settings | any `CodeHostError`: no file read, the last comment stays | ERROR log with run id, repository and PR number; no result published; after a decision command: `publish_decision_answer()`, still under the lock (not when the wait for the lock runs out) |
| D2. Read the settings | `RepositoryConfigError`, or `UnusableFileError` for the file itself | `render_problem_comment()`: one safe list line per problem, no LLM call |
| D2. Start a check? | trigger switched off, or neither documents nor jira: in the config | INFO log, nothing published |
| D2. Jira card or documents | no Jira login on the server (`LinkedDocumentError`), `TaskNotFoundError` (404), `MissingDoneWhenError` | `render_problem_comment()`: one safe list line per problem, no LLM call |
| D2. Jira card or documents | other `TrackerError` (401, 403, 429, 5xx, timeout, network): the last comment stays, run failed, delivery can be resent | ERROR log with run id, repository and PR number; no result published; after a decision command: `publish_decision_answer()`, still under the lock (not when the wait for the lock runs out) |
| D2. Jira card or documents | other `TrackerError` after a decision stored in this run: `JIRA_UNAVAILABLE_PROBLEM` with the decision, no Jira text | `render_problem_comment()`: one safe list line per problem, no LLM call |
| D2. Jira card or documents | none | INFO log, nothing published |
| D2. Jira card or documents | none, after a decision command | `render_decision_comment()`: the answer only |
| D2. Jira card or documents | every file dropped by `ignored_paths` or the noise filter (`NothingToCheckError`): no LLM call | `render_problem_comment()`: one safe list line per problem, no LLM call |
| D2. Very large PR | only secret-store files (`OnlySecretStoresError`): no LLM call | `render_problem_comment()`: one safe list line per problem, no LLM call |
| D2. Mask secrets | only secret-store files (`OnlySecretStoresError`): no LLM call | `render_problem_comment()`: one safe list line per problem, no LLM call |
| D2. Load the documents | unknown name (`LinkedDocumentError`) | `render_problem_comment()`: one safe list line per problem, no LLM call |
| D2. Load the documents | not `.md`, not in the base branch at the base sha, or empty | `render_problem_comment()`: one safe list line per problem, no LLM call |
| D2. Load the documents | over 1 MB, not UTF-8 or not a file (`UnusableFileError`) | `render_problem_comment()`: one safe list line per problem, no LLM call |
| D2. Load the documents | setup, temporary or broken answer (other `CodeHostError`) | ERROR log with run id, repository and PR number; no result published; after a decision command: `publish_decision_answer()`, still under the lock (not when the wait for the lock runs out) |
| D3. Check a very large PR | `CodeSearchError` (Cloudflare down or allowance used up, Voyage, rewrite call) | `render_problem_comment()`: our own reason (`CodeSearchError.public_reason`) + '`/drift check`', the provider's text only in the log; `PlannedComment.is_failure`: outcome failed, `RunProgress.error_type` |
| D3. Still the newest commit? | head moved during the check | INFO log, no result published: the waiting run of the new head publishes; after a decision command: `publish_decision_answer()` |
| D2. Read the settings | any other error | ERROR log with run id, repository and PR number; no result published; after a decision command: `publish_decision_answer()`, still under the lock (not when the wait for the lock runs out) |
| D3. Check | any other error | ERROR log with run id, repository and PR number; no result published; after a decision command: `publish_decision_answer()`, still under the lock (not when the wait for the lock runs out) |
| D3. Publish | any other error | ERROR log, nothing published, no second try: after a decision command its author gets no answer; a stored decision still counts |
| ERROR log with run id, repository and PR number; no result published; after a decision command: `publish_decision_answer()`, still under the lock (not when the wait for the lock runs out) | afterwards | D3. Save the run |
| `render_problem_comment()`: one safe list line per problem, no LLM call | afterwards | D3. Still the newest commit? |
| `render_decision_comment()`: the answer only | afterwards | D3. Still the newest commit? |
| `render_problem_comment()`: our own reason (`CodeSearchError.public_reason`) + '`/drift check`', the provider's text only in the log; `PlannedComment.is_failure`: outcome failed, `RunProgress.error_type` | afterwards | D3. Still the newest commit? |
| INFO log, no result published: the waiting run of the new head publishes; after a decision command: `publish_decision_answer()` | afterwards | D3. Save the run |
| ERROR log, nothing published, no second try: after a decision command its author gets no answer; a stored decision still counts | afterwards | D3. Save the run |

</details>

<details>
<summary>The code behind each step</summary>

| Step | Code and details | Next, when |
|---|---|---|
| **D1. Event** | signed `pull_request` or `issue_comment` delivery that passed the action filters; a comment must also be a PRDrift command from an OWNER, MEMBER or COLLABORATOR, otherwise 202 ignored, not recorded | — |
| **D1. Record a merge** | signed `pull_request` delivery, action closed · `webhooks.py` `record_merge()`: `read_pull_request_merge()`; `RunHistory.save_merge()`: `pull_request_merges`, INSERT ... ON CONFLICT DO NOTHING; no delivery record, no check (ADR-0016) · 202 merge recorded, or duplicate | — |
| **D1. Claim the delivery** | `DeliveryLog.remember_delivery`(tenant, id, event, action): claim as 'received' a new id, a 'failed' one, or a 'received' one not refreshed for 15 minutes (its run died); files: `data/webhook_deliveries.jsonl`, last 10 000, one threading.Lock, atomic rewrite, no await; postgres: INSERT ... ON CONFLICT DO UPDATE ... WHERE claimable RETURNING, no row back = duplicate, also after a restart or in a second process · 202 accepted | — |
| **D1. Background run** | `BackgroundTasks`: `webhooks.py` `run_check_in_background()` builds the LLM and GitHub clients, closes GitHub after the run · during the run: `keep_delivery_fresh()`: `DeliveryLog.refresh_delivery()` every 5 minutes on a daemon thread; `StorageWriteError` = WARNING · after the run: `DeliveryLog.finish_delivery()`: 'failed' for outcome failed or a client error, 'done' otherwise; `StorageWriteError` = WARNING, the row stays 'received' until stale | — |
| **D1. One run per PR** | `ingest_webhook.py` `process_pull_request_event()`: `WebhookStorage.pull_request_lock.hold`(tenant, repository id, PR number) around the whole run (ADR-0019); a second run of the PR waits here | — |
| **D2. Read the settings** | `DiffSource.get_pull_request_refs()`: PR JSON only, never too large · `DiffSource.get_branch_head_sha()`, once per run: base sha = the base branch's last commit now, not the PR's base.sha · `read_repository_config()`: `.prdrift.yml` at the base sha; missing file gives defaults; `parse_repository_config()` | — |
| **D2. Start a check?** | `decide_trigger()` with default settings: no GitHub call · `decide_trigger()` with the real settings | `pull_request`: base branch name from the payload → D2. Read the settings<br>`issue_comment`: payload has no commits → D2. Read the settings<br>`/drift approve` or `/drift reject` → D2. Store a decision |
| **D2. Store a decision** | `requirement_decisions.py` `decide_from_comment()`: the name must be in `.prdrift.yml`, or be jira:{KEY} of the branch's card (`find_document_to_decide()`); `load_document_review()`, `review_requirements()`; no ids: every waiting one, ids: those of the newest version, but accepting one without a quote in the PRD is refused; `save_requirement_decisions`(comment author, '`pr_command`') | not in the config, unknown id, reject without ids, file storage, no stored list (`DecisionError`): Nothing decided: {reason}, the check still runs → D2. Get the changes<br>decision message on top of the comment, also of a later problem comment; an id with this decision already is not stored again → D2. Get the changes |
| **D2. Get the changes** | `pull_request_diff.py` `read_pull_request_diff()`, once per run (ADR-0015): no `ignored_paths`: `get_pull_request_change()`, `parse_unified_diff()`, `filter_changed_files()`; 406 or `ignored_paths`: `get_pull_request_refs()` + `list_pull_request_files()`, filter; both: `assemble_unified_diff()` of the kept files | — |
| **D2. Jira card or documents** | `find_task_key()`: a key of the jira: project at the start of `CodeChange.head_ref` · `load_task_snapshot()`: `TaskReader` (`jira.py` `read_jira_task()`), `build_task_snapshot()`; before any LLM call · `find_linked_documents()`: changed files against `.prdrift.yml` | key found: the card only, no documents entry<br>no key, or no jira: in the config: Jira never called<br>filtered diff over 200 000 characters (`check_pr.py` `MAX_DIFF_CHARACTERS`): no `filter_diff()` on it → D2. Very large PR |
| **D2. Mask secrets** | `filter_diff()` once per run, after the size limit (PRD NFR-6); `RunProgress.note_secret_filter()`: counts per kind | — |
| **D2. Very large PR** | `retrieved_code.py` `RetrievedCodeCheck`(`WebhookStorage.code_search`, kept files, `make_head_file_reader()`: files at the head commit); nothing read or embedded yet; `RunProgress.check_prompt_version` = v5 | — |
| **D2. Load the documents** | `load_registered_documents()`: every document: entry, `SnapshotStore.load_document_review`(tenant, `DocumentKey(name)`), before any LLM call; no file read · `store_linked_documents()`: `store_linked_document()` for each, reads it at the base sha, `WebhookStorage.save_source_document`: `data/sources/{sha256}/{file` name}; all before any LLM call · `ingest_document()` with this `run_id`, `DocumentKey`(path, `RepositoryKey` from the payload's repository.id) and the `WebhookStorage` snapshot store (`entrypoints/api/dependencies.py` `get_webhook_storage()`): Flow A · `ingest_task_document()`: `ingest_snapshot()` as `DocumentKey('jira:{KEY}')`, no repository: the same document as prdrift ingest `--jira` | all prd: entries<br>each prd: entry: `ingest_repository_document()`<br>each document: entry → D2. Requirements in force<br>postgres: `load_document_review`(path + repository) → D2. Requirements in force<br>files: keeps no decisions: `choose_unapproved_requirements()`, every one with its quote in the PRD → D2. Requirements in force |
| **D2. Requirements in force** | `choose_requirements_for_check()`: `review_requirements()` on the newest set; every requirement in force is checked (`RequirementReview`.checked); new ones wait, new readings and lost ones are told, ungrounded ones (quote not in the PRD) are never checked · `DocumentRequirements`: name, content hash, accepted requirements, version, `RequirementReview`, `is_approval_kept`, ungrounded | nothing accepted, or no quote in the PRD: not checked, both kinds shown → D3. Write the comment<br>no requirements: no `check_pr` call → D3. Write the comment<br>over the cap → D3. Check a very large PR |
| **D3. Same check before?** | `make_check_cache_key()`: sha256 of tenant, snapshot content hash, requirement list (ids, texts, quotes), sha256 of the filtered diff, extraction and `check_pr` prompt versions, provider, model · `WebhookStorage.check_cache.load_check_result`(tenant, key) files: `data/check_cache/{key}.json`; postgres: UPDATE `check_cache` SET `last_used_at` ... RETURNING `check_result`; a damaged entry is logged and ignored · `replace_model_not_in_this_pr()` (entries saved before ADR-0024) | hit: 0 LLM calls<br>miss → D3. Check |
| **D3. Check** | `check_pr()` with this `run_id`: Flow B, then save to the cache (postgres: INSERT ... ON CONFLICT DO UPDATE); `StorageWriteError` is logged, the paid result is still published | — |
| **D3. Check a very large PR** | `RetrievedCodeCheck.check_requirements()`: first use makes the embedders (`ValueError`: 'not set up', no setting named), `chunk_pull_request()` of the kept files; `select_code()` (Code chunking section); per requirement: `format_chunks_as_diff()` in file order, `make_check_cache_key`(one requirement, `code_search_model`), cache or one `check_pr()` v5 call, saved; no chunks: MISSING, no call; only 'Text addressed to an AI reviewer' reports kept | — |
| **D3. Unread files** | `unread_files.py` `mark_not_verified()` after the cache (ADR-0015): with dropped files that may hold the requirement (`file_kinds.py`: file type against category) or unlisted ones, MISSING → `NOT_VERIFIED`, the files named in the reason; over the cap also the kept files unreadable at the head (`add_dropped_files()`, reason `unreadable_at_head`) | — |
| **D3. Write the comment** | `render_pull_request_comment()`: decision message, one section per PRD (how many accepted requirements were checked, statuses, folded 'Waiting for the PM': new with PRD sentence and flags, new readings, lost; 'Quote not in the PRD': the ungrounded ones), 'N secrets were masked' and the skipped secret stores (no values, no places), footer with the run's cost; over the cap: `RetrievedCodeCheck.close()` first (embedding ledger entries), the retrieved-code note, 'Not judged' under undocumented behaviour, check calls and cached answers after the cost | — |
| **D3. Still the newest commit?** | `PlannedComment`(body, checked head); `DiffSource.get_pull_request_head_sha()`: the head now | — |
| **D3. Publish** | `publish_planned_comment()`: load the stored comment of the PR (a failed read is a WARNING: the publisher searches for ours), `Publisher.publish_pull_request_comment`(body, result fingerprint, stored comment): same result → PATCH in place; changed → minimize the old one + POST a new one (ADR-0020); save the comment it is in now (a failed save is a WARNING); then the lock is released · INFO log with run id | — |
| **D3. Save the run** | `save_run_record()`: `make_run_record()` from `RunProgress`; `RunHistory.save_run()`: `analysis_runs`, and for a published run `run_document_checks` + `requirement_statuses` (verbatim diff quote, no diff; `code_selection` over the cap), one transaction; file storage: nothing; `StorageWriteError`: WARNING | — |

</details>

<details>
<summary>Notes</summary>

The route only verifies, drops repeats and answers 202 (NFR-1). The work runs after the answer in a
worker thread of `BackgroundTasks`. `process_pull_request_event()` gets every dependency as a
parameter, so a queue worker can call it later unchanged. It builds the whole comment first and
publishes it in one step, so a failed run leaves the old comment as it was (ARCHITECTURE §8).

Only a run that reaches a comment, a stale head or an error writes a record: the outcome is
`published` (also the answer to a decision command on a PR that no PRD covers), `problem_comment`, `skipped` or `failed` with
`error_type`. A `skipped` run has no `error_type`, also when its code search failed before the push was
seen: the table refuses it there, and the log keeps the error. Statuses are kept only for `published`, because only they were shown in the PR.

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

</details>

## GitHub adapter (`adapters/vcs/github.py`, PRD F-14)

`GitHubClient` reads a pull request and keeps one visible PRDrift comment in it. The diagram shows the comment.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    v_body(["The new comment text"]) --> v_known["Do we know our<br/>earlier comment?"]
    v_known -->|"no"| v_search["Search the conversation<br/>for it"]
    v_known -->|"yes"| v_same["Same result<br/>as before?"]
    v_search -->|"found"| v_same
    v_search -->|"not found"| v_new["Add a new comment"]
    v_same -->|"yes"| v_edit["Edit it in place:<br/>nobody is notified"]
    v_same -->|"no"| v_fold["Fold it as outdated"]
    v_fold --> v_new
    v_edit --> v_result(["Remember the comment"])
    v_new --> v_result
```

<details>
<summary>When it goes another way (8 cases)</summary>

| At | When | What happens |
|---|---|---|
| Read a PR with its diff | bad name or number | `ValueError`, no request sent |
| Read a PR with its diff | 406 | `DiffTooLargeError`: the caller assembles the diff from the file list (ADR-0015) |
| Publish: search for it | 3000 read, no marker | `CodeHostError`: nothing published, ERROR log |
| Read a PR with its diff | 401 or 404 | `CodeHostSetupError`: names the repository, not the token |
| Read a PR with its diff | any 429; 403 with x-ratelimit-remaining 0, retry-after or 'rate limit' in the message | `CodeHostTemporaryError` with `retry_at` (UTC): retry-after first, then the hourly reset; None when GitHub gives no time |
| Read a PR with its diff | 5xx, timeout, network error | `CodeHostTemporaryError`, `retry_at` None |
| Read a PR with its diff | 403 otherwise | `CodeHostSetupError`: check the token's permissions |
| Read a PR with its diff | any other 4xx | `CodeHostError` with GitHub's message |

</details>

<details>
<summary>The code behind each step</summary>

| Step | Code and details | Next, when |
|---|---|---|
| **Caller** | caller: Flow D | `get_pull_request_change`(repository, number) → Read a PR with its diff<br>`get_pull_request_refs`(repository, number) → Read only the branches<br>`list_pull_request_files`(repository, number) → List the changed files<br>`publish_pull_request_comment`(repository, number, body, `result_fingerprint`, `stored_comment`) → Publish: known comment? |
| **Read a PR with its diff** | `check_repository()`: `owner/repo` only; `check_pull_request_number()`: 1 or more · GET `/repos/{r}/pulls/{n}` (JSON): base ref + sha, head ref + sha · same path, Accept: `application/vnd.github.diff` · GET `/pulls/{n}/files`, 100 per page, until a short page or 3000 files · `CodeChange`: base and head ref, `head_sha`, `changed_files`, diff | — |
| **Read only the branches** | same checks; GET `/repos/{r}/pulls/{n}` (JSON) only: `PullRequestRefs`: base and head ref, `head_sha` | — |
| **List the changed files** | same checks; GET `/repos/{r}/pulls/{n}` (JSON): `changed_files` = the PR's file count · GET `/pulls/{n}/files`, 100 per page, until a short page or 3000 files · `convert_listed_file()`: status → `change_kind`, patch: `remove_windows_line_ends()`, → `changed_line_ranges`; no patch + 0 changes: binary, or read in full for renamed / copied / changed and an empty file (sha = `EMPTY_FILE_SHA`); copied: no `previous_path`; no patch + changes: patch None (not read) · `PullRequestFiles`: `changed_files`, `total_file_count` (WARNING when above the listed files) | — |
| **Publish: known comment?** | body must hold the marker &lt;!-- prdrift --&gt;, else `ValueError` · `publish_on_comment`(stored comment) | stored comment<br>none stored → Publish: search for it<br>same fingerprint → Publish: edit in place<br>changed fingerprint → Publish: fold as outdated |
| **Publish: search for it** | GET /user once: the token's own login · GET `/issues/{n}/comments`, 100 per page: newest comment by our login with the marker, its fingerprint from its body · `publish_on_comment`(found comment): the same three ways | found<br>none, or the marker only in other users' comments → Publish: new comment |
| **Publish: edit in place** | PATCH `/issues/comments/{id}` (no comment list read) | 404: the comment was deleted → Publish: search for it |
| **Publish: fold as outdated** | POST /graphql minimizeComment(`node_id`, OUTDATED); an errors list with HTTP 200 is a failure | ok → Publish: new comment<br>failed: WARNING → Publish: edit in place |
| **Publish: new comment** | POST `/issues/{n}/comments` | — |
| **Publish: result** | `PullRequestComment`: id, `node_id`, fingerprint; Flow D stores it | — |

</details>

<details>
<summary>Notes</summary>

`GitHubClient(token)` implements two ports: `DiffSource` (`application/diff_source.py`) and
`Publisher` (`application/publisher.py`); Flow D calls it.
The token comes from `PRDRIFT_GITHUB_TOKEN`
(`config.GITHUB_TOKEN`) and lives only in the HTTP client's headers: never stored on the object,
logged or put in a message. Every request waits at most 30 s (opening the connection at most 10 s).
`local_git.py` does not implement `DiffSource` yet: it reads two branches, not a PR by number.
`get_file_text()` is described in "Linking and triggers". `get_pull_request_head_sha()` reads only
the PR JSON (`head.sha`): Flow D asks it just before publishing. `get_pull_request_refs()` reads the
same JSON for both branch names and the head commit. `get_branch_head_sha()` reads
`GET /repos/{r}/git/ref/heads/{branch}`: Flow D reads the config and the PRDs at that commit, because
the PR's `base.sha` can be older than the base branch. `list_pull_request_files()` asks no diff, so a `406` cannot
stop it; `read_pull_request_diff()` calls both when it assembles the diff (ADR-0015).

The same error mapping (`raise_for_error_status()`) covers every request in the diagram, not only
the first one. The comment body comes from `render_pull_request_comment(document_checks, head_sha,
run_id, provider, model, cost_usd)` in `domain/pull_request_comment.py`, or from
`render_problem_comment(problem, run_id)` when no check could run:

| Part | What is in it |
|---|---|
| First line | the marker `<!-- prdrift -->` |
| One section per linked PRD | heading with the PRD path, then the three parts below; for the PR's Jira card "Jira card: {KEY}, version N" and the line that the requirements are AI-extracted from its "Done when" section |
| Table | `REQ-ID \| Status \| Reason \| Evidence` for every status except `MISSING`; "No requirements were checked." when there are no statuses at all |
| Quote not in the PRD | only when the model quoted a sentence the PRD does not have: those requirements, folded, with the quote; never checked, cannot be accepted |
| Undocumented behaviour | one list line per item; "None found." when empty |
| Not implemented in this diff | only when there are `MISSING` items: an open section with neutral wording (forgotten or planned for a later PR, no merge block; PRD OQ-9) and one list line per item |
| Footer | short commit id (a later push can make the comment out of date; there is no debounce yet), run id, provider/model, cost summed from the run's ledger entries in memory, so a lost ledger line changes nothing (the dollar amount; "cost n/a (free provider)" when the run's provider is in `FREE_PROVIDERS`, as in the CLI; "cost unknown" when no call of a paid run came back with token counts (a run where only some calls lack them shows the sum of the priced ones); $0.0000 when the run made no LLM call); kept when the comment is cut |
| Model text (reason, evidence, behaviour), PRD path, problem text | marker removed (repeated until none is left), `\` doubled, `<` `>` as `&lt;` `&gt;`, Markdown marks (square brackets, `!`, the backtick, `*`, `_`, `~`) with a backslash (no links, images or bold; a bare URL is still linked by GitHub), `@` + zero-width space; in a cell `\|` escaped and new lines as `<br>`; a list item is one line, and a leading `#`, `+`, `-` or `1.` is escaped |
| Size | the part above the footer is cut so the whole comment fits 60 000 characters, with a note naming the run (GitHub's limit is 65 536) |

</details>

## Linking and triggers (`application/triggers.py`, `application/link_pull_request.py`, PRD F-06, F-12)

Which events start a check, and which documents a pull request is checked against. The settings come from the base branch, because the author of a pull request writes its own branch.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart LR
    t_event(["Event"]) --> t_rules["Right action, switched on,<br/>author has access?"]
    t_rules -->|"no"| t_skip(["No check"])
    t_rules -->|"yes"| t_key["Does the branch start with a card key<br/>of the configured Jira project?"]
    t_key -->|"yes"| t_card(["That card only"])
    t_key -->|"no"| t_docs(["Documents whose paths<br/>match the changed files"])
```

<details>
<summary>When it goes another way (5 cases)</summary>

| At | When | What happens |
|---|---|---|
| Conditions for a pull request | first failed condition | None + INFO log with the reason; the comment text is never logged |
| Conditions for a comment | first failed condition | None + INFO log with the reason; the comment text is never logged |
| Read a file of the base branch | 404 | None: the file is not in that commit |
| Read a file of the base branch | not a file, over 1 MB, not UTF-8, or a path `check_repository_path()` refuses (no request) | `UnusableFileError` with a clear message: a problem comment |
| Read a file of the base branch | no or broken base64 from GitHub | `CodeHostError` with a clear message: log only |

</details>

<details>
<summary>The code behind each step</summary>

| Step | Code and details | Next, when |
|---|---|---|
| **Event** | `PullRequestEvent` or `IssueCommentEvent` · event type | `decide_trigger`(event, `repository_config`)<br>`pull_request` → Conditions for a pull request<br>`issue_comment` → Conditions for a comment |
| **Conditions for a pull request** | action is opened, synchronize, reopened or `ready_for_review`; `on_pull_request` is on; not a draft · `Trigger.PULL_REQUEST` | all true |
| **Conditions for a comment** | action is created; the issue is a PR; first line is `/drift check` (case and outer spaces ignored); or `/drift approve` or `/drift reject` with a document name, at most 4,000 characters; `comment_command` is on; author is OWNER, MEMBER or COLLABORATOR · `Trigger.COMMENT_COMMAND` | all true |
| **Read a file of the base branch** | `GitHubClient.get_file_text`(repository, path, base sha): GET `/repos/{r}/contents/{path}`?ref=sha, base64 to text | `.prdrift.yml` text → Read the settings |
| **Read the settings** | `config.parse_repository_config`(text, `file_name`): size, aliases, nesting, duplicate keys, field checks · `RepositoryConfig` | `find_task_key`(`repository_config`, head branch) → Card key in the branch name<br>`find_linked_documents`(`repository_config`, `changed_files`) → Documents by paths |
| **Card key in the branch name** | jira: project set, and the branch is {project}-{n} or starts with {project}-{n}-; n has no leading zero · 'DRIFT-41': the PR is checked against that card only · None: the documents below | yes<br>no |
| **Documents by paths** | drop files matching `ignored_paths` · keep documents whose paths match a remaining file (`matches_any_pattern()`: `PurePosixPath.full_match`) · list of `DocumentMapping`, in config order; empty when none | — |

</details>

<details>
<summary>Notes</summary>

Flow D calls them. The config and
the PRD are read from the base branch's last commit, because the PR branch is written by the PR author.

Patterns are limited when the config is checked, because a glob becomes a regular expression that
cannot be stopped: at most 3 wildcards and 2 `**` per pattern, 100 patterns per config; `\` and a
trailing `/` are refused, because such a pattern would silently match nothing.

`config.load_repository_config(path)` is now a thin wrapper for the CLI: it handles a missing file, a
folder, the size on disk and the text encoding, then calls `parse_repository_config()`.

</details>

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

No model is called without a line in the ledger: tokens, price and time, never the text of a prompt or an answer.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    g_call(["Prompt and the<br/>expected answer form"]) --> g_price["Is the price<br/>known?"]
    g_price --> g_ask["Ask the model"]
    g_ask --> g_valid["Does the answer<br/>fit the form?"]
    g_valid --> g_line["Write a ledger line,<br/>also for a failed call"]
    g_line --> g_result(["The answer<br/>or the error"])
```

<details>
<summary>When it goes another way (3 cases)</summary>

| At | When | What happens |
|---|---|---|
| Known price? | paid model without a price | `ValueError` before any call |
| Ledger line | write fails: `StorageWriteError` (OSError, SQLAlchemyError, run id not a UUID, input hash not a sha256) | ERROR log with the whole entry; the answer or the original error still goes on |
| Ledger line | failed call | the same exception reaches the caller |

</details>

<details>
<summary>The code behind each step</summary>

| Step | Code and details | Next, when |
|---|---|---|
| **Input** | `extract_requirements()` or `check_pr()` prompt, response model, prompt name and version, `run_id`, `run_entries` (required: the run's list in memory) | — |
| **Known price?** | `domain/cost.py` `check_price_is_known()` | — |
| **Ask the model** | `LLMClient.ask_for_json()` see LLM clients | LLMProviderError (incl. LLMTimeoutError), LLMResponseError → Ledger line |
| **Check the answer** | `response_model.model_validate_json()` `domain/models.py` | `ValidationError` → Ledger line<br>valid → Ledger line |
| **Ledger line** | `application/accounting.py` `LedgerEntry` tokens, cache tokens, ms, `cost_usd`, ok, `error_type`, `model_version`, `input_hash`, `tenant_id`, `stop_reason` · `domain/cost.py` `compute_cost_usd()`: None for free providers · `run_entries.append()`, before the ledger write and for failed calls too; the caller sums the list for the run's cost (footer, CLI, API) · `Ledger.append_entry()`: `JsonLinesLedger`: `data/ledger.jsonl`, one JSON line per call (a required argument: no ledger = `TypeError`); `read_ledger()` reads it back, skips a broken line with a WARNING; `PostgresLedger`: one INSERT into `llm_calls` | ok → Result |
| **Result** | validated `ExtractionResult` or `CheckResult` | — |

</details>

<details>
<summary>Notes</summary>

`extract_requirements()` and `check_pr()` never call a client directly: they pass the prompt and
their Pydantic model to `ask_with_accounting()`. The ledger keeps facts only, never prompt or answer
text (ADR-0003 §1, §7).

</details>

## LLM clients (used by the accounting wrapper)

One interface, three clients, five provider names.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart LR
    l_name(["Provider name"]) --> l_factory["Build the client"]
    l_factory --> l_ollama["Ollama client"]
    l_factory --> l_compat["OpenAI-compatible client:<br/>Cloudflare, Groq, Ollama"]
    l_factory --> l_claude["Anthropic client"]
    l_ollama --> l_answer(["Text, tokens, time<br/>and stop reason"])
    l_compat --> l_answer
    l_claude --> l_answer
```

<details>
<summary>When it goes another way (10 cases)</summary>

| At | When | What happens |
|---|---|---|
| Build the client | unknown provider, no API key, bad timeout | `ValueError` before any call |
| Ollama client | stop reason length or window 95% full | LLMResponseError with the answer: cut off, trimmed prompt, refusal or broken schema |
| OpenAI-compatible client | finish reason length; Groq 400 `json_validate_failed`; Cloudflare JSON Mode couldn't be met | LLMResponseError with the answer: cut off, trimmed prompt, refusal or broken schema |
| Anthropic client | `max_tokens`, context window, refusal, `schema_enforcement_failed` | LLMResponseError with the answer: cut off, trimmed prompt, refusal or broken schema |
| Ollama client | SDK error, server down | LLMProviderError: `status_code`, `is_temporary` for 429 and 5xx, `retry_after_seconds` from the header |
| OpenAI-compatible client | SDK error after its 1 retry | LLMProviderError: `status_code`, `is_temporary` for 429 and 5xx, `retry_after_seconds` from the header |
| Anthropic client | SDK error after its 1 retry | LLMProviderError: `status_code`, `is_temporary` for 429 and 5xx, `retry_after_seconds` from the header |
| Ollama client | httpx connect or read timeout, no retry | LLMTimeoutError (an LLMProviderError): always temporary, `waited_seconds`, 'try again later or pick another provider' |
| OpenAI-compatible client | APITimeoutError: at most about 2 x timeout | LLMTimeoutError (an LLMProviderError): always temporary, `waited_seconds`, 'try again later or pick another provider' |
| Anthropic client | APITimeoutError: at most about 2 x timeout | LLMTimeoutError (an LLMProviderError): always temporary, `waited_seconds`, 'try again later or pick another provider' |

</details>

<details>
<summary>The code behind each step</summary>

| Step | Code and details | Next, when |
|---|---|---|
| **Settings** | `PRDRIFT_LLM_PROVIDER`, default cloudflare `config.py` reads it, the factory checks it · `PRDRIFT_LLM_TIMEOUT_SECONDS`, default 300 `config.read_llm_timeout_seconds()` checks it; connect limit `LLM_CONNECT_TIMEOUT_SECONDS` = 10 | one timeout for every client → Build the client |
| **Build the client** | `adapters/llm/factory.py` `make_llm_client`(provider, model) `DEFAULT_MODELS` = the provider list · `cli.py` timeout hint | `list_ready_providers()`: every variable in `API_KEY_VARIABLES` set<br>ollama → Ollama client<br>ollama-openai, groq, cloudflare → OpenAI-compatible client<br>anthropic, `ANTHROPIC_API_KEY` → Anthropic client |
| **Ollama client** | `adapters/llm/ollama_client.py` `OllamaClient`: format=schema, `num_ctx` · Ollama: localhost:11434 | — |
| **OpenAI-compatible client** | `adapters/llm/openai_compat.py` `OpenAICompatibleClient`: `response_format`, answer limit `MAX_ANSWER_TOKENS` = 16000, groq 6000 (free tier 8000 tokens a minute) (`max_completion_tokens`; `max_tokens` for ollama-openai) · Ollama /v1, api.groq.com or `api.cloudflare.com/.../accounts/{account_id}/ai/v1` | — |
| **Anthropic client** | `adapters/llm/anthropic_client.py` `AnthropicClient`: `output_config` `json_schema`, schema via `anthropic.transform_schema()` · api.anthropic.com | text block, not the thinking block → Answer |
| **Answer** | `adapters/llm/json_text.py` `strip_code_fence()` · `application/llm_client.py` LLMAnswer: text, tokens, `duration_ms`, `stop_reason` · `adapters/llm/call_log.py` `log_llm_call()`: one DEBUG line per call, before the stop checks | — |

</details>

<details>
<summary>Notes</summary>

Every entry point builds one client with `make_llm_client(provider, model)` and passes it down: `cli.py`
from `--provider` / `--model`, `checks.py` per request, the webhook per background run, and
`lifespan()` once at startup only to check the settings;
`extract_requirements()` and `check_pr()` see only the `LLMClient` port, never a provider. The three
client classes name the port explicitly (`class AnthropicClient(LLMClient)`); test fakes match it by
shape only (`typing.Protocol`).

</details>

## Eval cases (`evals/`, PRD F-16, outside `src/`, nothing in `src/` imports them)

A case is a PRD, sometimes with a pull request, and the right answer. Most cases are made by code from a correct pair.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart LR
    n_pair(["A correct PRD<br/>and its code"]) --> n_mutate["Change one thing<br/>on purpose"]
    n_mutate --> n_check["Check the case:<br/>quotes, statuses"]
    n_check --> n_case(["Case with the<br/>right answer"])
    n_hand(["Cases labelled<br/>by hand"]) --> n_case
```

<details>
<summary>When it goes another way (2 cases)</summary>

| At | When | What happens |
|---|---|---|
| Change one thing | `MutationNotOffered` | skipped: {case id}: {reason} exit code 1 only when nothing was written |
| Change one thing | `MutationNotApplicable` | NOT written: {case id}: {reason} exit code 1 |

</details>

<details>
<summary>The code behind each step</summary>

| Step | Code and details | Next, when |
|---|---|---|
| **A correct pair** | `evals/bases/{name}/` `prd.md`, `base.yaml`, before/, after/ (no code: extraction mutations only) · python -m evals.generator `--bases` `--base` `--mutation` `--seed` `--out` · `base_pair.py` `load_base_pair()` every requirement has its code, no deleted files, all code parses | — |
| **Change one thing** | `mutations.py` MUTATIONS[kind](pair, Random(case id)) drift: `negative_control`, `drop_function`, `flip_rule`, `add_unrequested_behaviour`, `touch_unrelated_file`, `drop_some_parts` extraction: `plant_requirement`, `add_non_requirement` · `base_pair.py` `make_diff()` before → changed after | changed PRD or code + `ExpectedAnswer` |
| **Check and write** | `case_format.py` `EvalCase` quotes are in the PRD and differ, no `NOT_IN_THIS_PR`, statuses and diff only in a drift case · `write_case()` never overwrites a case | — |
| **Case** | `evals/cases/{base}-{kind}-{seed}/` `prd.md`, `change.diff`, `expected.yaml`, head/ when the code is searched · `load_case()`, `load_cases()` | — |
| **Cases by hand** | `cases/case1`–`9.diff`, `criteria.md`, `expected.md` | converted by hand to kind `hand_labelled`; kept equal by `test_eval_case_files.py` → Case |

</details>

### Eval run (`evals/run_evals.py`)

The cases go through the same code as a real pull request; the answers are compared by code, not by a model.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    r_cases(["Cases"]) --> r_run["Run the product's extraction<br/>or check on each case"]
    r_run --> r_match["Compare with the<br/>right answer"]
    r_match --> r_metrics["Precision, recall,<br/>price, time"]
    r_metrics --> r_report(["Report; a full run<br/>is committed"])
    r_report --> r_summary(["Summary that<br/>compares runs"])
```

<details>
<summary>When it goes another way (4 cases)</summary>

| At | When | What happens |
|---|---|---|
| Run a case | broken or cut answer, also of a query rewrite | outcome `invalid_answer`: everything counts as wrong |
| Run a case | any other failure | outcome error: the run goes on, exit code 1 at the end |
| outcome `invalid_answer`: everything counts as wrong | afterwards | Compare |
| outcome error: the run goes on, exit code 1 at the end | afterwards | Compare |

</details>

<details>
<summary>The code behind each step</summary>

| Step | Code and details | Next, when |
|---|---|---|
| **Start** | python -m `evals.run_evals` `--cases` `--case` `--provider` `--model` `--retrieval-only` `--use-cache` `--out` `--extraction-prompt-version` `--check-prompt-version` · `tests/unit/test_run_evals_real_call.py` pytest -m eval, by hand | — |
| **Load the cases** | `case_format.py` `load_cases()` no case to run: exit code 1 | — |
| **Run a case** | `run_case()`, one by one one `run_id` per case · `extract_requirements()` · `filter_case_files()` noise filter + the case's `ignored_paths` · `check_pr()` exact cache only with `--use-cache` · `RetrievedCodeCheck` over the case's head/ files · `mark_not_verified()` · `RetrievedCodeCheck.get_code_search()` query from the case's `query_rewrite`, at least 20 chunks for recall@20 | extraction<br>drift<br>up to 200 000 characters<br>over the cap<br>`--retrieval-only`: cases with `code_parts`, no LLM |
| **Compare** | `matching.py` `match_quotes()`, `is_undocumented_behaviour_right()`, `find_place()` · `case_result.py` `CaseResult` `evals/results/{UTC` `time}_{provider}_{model}/{case_id}.json`, git-ignored; with its ledger entries | — |
| **Metrics** | `metrics.py` `compute_metrics()` extraction, drift, retrieval; exact 90% intervals; undefined = `n/a`; failed cases named and left out, except the tokens and dollars they cost | — |
| **Report** | `report.py` `build_report()` totals, levels, groups, cost, what went wrong per case; a failed call by its error type only · `local_git.py` `run_git()` git describe: commit, -dirty · printed; `report.md` next to the raw results · `evals/reports/{UTC` `time}_{provider}_{model}.md` and `.csv`, committed | full measurement: all cases of `evals/cases`, none failed, no `--use-cache`<br>`.csv` → Summary of runs |
| **Rows for tables** | `case_rows.py` `make_case_row()`, `write_case_rows()` settings, counts, tokens, seconds; $ of answers, search texts and embeddings · `cases.csv` next to `report.md` | full measurement → Report |
| **Summary of runs** | `experiments/eval_summary.py` `--results` `--reports`; pandas, no model call · printed: a line per provider, model, prompt, k and code version; a warning when the runs are not comparable | — |

</details>

## Demo page (`demo/`, PRD F-18, outside `src/`, nothing in `src/` imports it)

A temporary page. The answers are made in advance and committed; a visitor can also ask a model live, within limits.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    p_ready["Ready PRDs and<br/>planted bugs"] --> p_build["Ask a model once,<br/>by hand"]
    p_build --> p_saved["Saved answers"]
    p_saved --> p_page(["The page"])
    p_reports["Eval reports"] --> p_page
    p_visitor(["Visitor"]) --> p_page
    p_page -->|"button"| p_limits["Daily limits"]
    p_limits --> p_live["The product's extraction<br/>and check, live"]
    p_live --> p_page
```

<details>
<summary>The code behind each step</summary>

| Step | Code and details | Next, when |
|---|---|---|
| **Planted bugs** | `evals/bases/shop-discounts/` the correct pull request · `demo/breakages.py` BREAKAGES, `make_breakage_diff()` · python -m `demo.build_examples` `--provider` `--model` `--breakage` by hand, a paid model costs money · `check_pr()` one accounted call per breakage · `demo/examples/{name}.json` diff, right answer, one real answer with the prompt hash, committed · `demo/saved_examples.py` `load_example()` | — |
| **Ready PRDs** | `demo/prds/{name}.md` English and Hebrew · python -m `demo.build_prds` by hand · `demo/prds/{name}.json` requirements with quotes · `demo/saved_prds.py` `read_prd()`, `load_extraction()` | — |
| **Numbers and cases of the evals** | `evals/reports/*.md` · `demo/eval_numbers.py`, `prices.py` newest report of each model, list price · `demo/eval_cases.py`, `case_table.py` `evals/reports/*.csv` + `*.md`, notes of `evals/cases/` mistakes in our words, no model text | the same runs |
| **Decisions made by measuring** | `demo/measured_decisions.py` numbers of ADR-0025 and the search method, compared by a test | — |
| **Code checks the model** | `demo/quote_check.py` ready answers DONE, each with another proof · `apply_status_gate()` the product's check, no model | — |
| **Pictures and cards** | python -m `demo.draw_scheme` · `demo/how_it_works_wide.svg`, `_phone.svg`; `_readme.svg` for `README.md` · `demo/inside.html`, `style.css`, `page_icon.svg` | — |
| **The page** | `demo/streamlit_app.py` → `page.py` `show_page()` model and visitor text only as `st.text()`, `st.code()` and text fields · browser: a PRD, a ready breakage or the visitor's own text | button, at most 10 per visit → Live answers |
| **Live answers** | `demo/live_check.py` `run_live_extraction()`, `run_live_check()` one accounted call each · `demo/limits.py` `DailyLimits` 60 calls, $0.10 in 24 hours, in memory · `extract_requirements()`, `check_pr()` · Claude Haiku 5.5 | — |

</details>

## Experiments and tools (outside `src/`, nothing in `src/` imports them)

Separate scripts, started by hand. They do not form one flow, so there is no diagram.

| Script | What it is for |
|---|---|
| `experiments/embedding_models.py` | which embedding model understands Hebrew requirements |
| `experiments/code_retrieval.py`, `search_ranking.py`, `miss_cost.py` | which code search is good enough for the check (ADR-0025) |
| `experiments/pull_request_chunk_timing.py` | how long the code search takes for a real PR |
| `experiments/eval_summary.py` | compares eval runs (see [Eval run](#eval-run-evalsrun_evalspy)) |
| `experiments/github_api_probe.py`, `drift_v0.py`, `drift_v1.py` | first spikes |
| `scripts/download_grammars.py` | tree-sitter grammars, after `uv sync` and in CI |
| `scripts/check_docs_sync.py` | compares the two PRD files |
| `scripts/select_pull_request_code.py` | shows by hand which code the search finds |

<details>
<summary>Options, inputs and outputs</summary>

| Step | Code and details | Next, when |
|---|---|---|
| **First spikes** | `experiments/drift_v0.py` early spike, text parsing · Ollama · `experiments/drift_v1.py` 12 checks on case1–3, `--provider` `--model` · `extract_requirements()` · `check_pr()` · `cases/criteria.md`, case1–`3.diff`, `expected.md` | truth copied from |
| **Which embedding model** | `experiments/embedding_models.py` `--models` `--pairs`; 3 multilingual models on CPU, cloudflare:@`cf/baai/bge-m3` through `CloudflareEmbedder`; top-1 and MRR en→he, en→ru, he→en, he→ru; distractor gap per language; size, load time, `texts/s`; a failed model is a 'not measured' row · `SentenceTransformersEmbedder` or `CloudflareEmbedder` + `rank_by_similarity()` · `experiments/data/embedding_pairs.json` · `experiments/results/embedding_models_{UTC` `time}.md`, git-ignored | pairs read from |
| **How long the code search takes** | `experiments/pull_request_chunk_timing.py` `--pull-request` label=base..head `--embedders` `--skip`; files, chunks, tokens, seconds per embedder; same chunks: cosine local vs Cloudflare, top-5 overlap · `chunk_pull_request()` + `embed_pull_request_chunks()` · `experiments/results/pull_request_chunk_timing_{UTC` `time}.md`, git-ignored | — |
| **What a missed piece of code costs** | `experiments/miss_cost.py` `--allowed-false-alarms` `--required-gap-share` `--source-commit` `--pairs` `--chunks-shown` `--ranking` `--dry-run`; retrieval gate step 0: hit, miss, negative, multi-chunk and partial runs; `chunk_item_codebases()`: each pair shown code of its own codebase; `also_contains` chunks never shown as neighbours; `a_hit`, `a_miss`, `d_neg`, `r_min` per language · `experiments/data/code_retrieval_pairs.json` · `chunk_source_file()` · `experiments/results/miss_cost_answers.jsonl`, git-ignored · `experiments/results/miss_cost_{UTC` `time}.md`, git-ignored | pairs read from<br>chunks of `src/prdrift` at `SOURCE_COMMIT` (git ls-tree + git show)<br>one saved answer per call, keyed by what the call showed; stops at the free daily quota and goes on later<br>`--ranking`: shows the top chunks of a real search; refuses a file made for other pairs → Save the ranking of a real search<br>held-out pairs (`--pairs`) → Code of another project |
| **Save the ranking of a real search** | `experiments/search_ranking.py` `--model` `--pairs`; dense search, header format, keyword queries; `rank_items()`: top 50 chunks per requirement and language, negatives too · `experiments/results/search_ranking_{model}__{pairs}.json`, git-ignored | — |
| **Which search finds the code** | `experiments/code_retrieval.py` `--models` `--formats` `raw/header` `--variants` `original/english/keywords/` `keywords-in-codebase/keywords-in-files` `--rerankers` `--rerank-setups` `--local-only` `--cache-dir` `--pairs` `--voyage-tier`; retrieval gate recall run over every chunk of the pool; recall@`5/10/20`, exact 90% interval of recall@5, MRR, median and worst place, multi-chunk shares; seconds per PR, $ per 1,000 PRs, code leaves machine · `evals/metrics.py` · `experiments/retrieval_search.py` `summarize_places()`; keyword filter: `split_into_words()`, `find_generic_words()`, `collect_words()`, `keep_code_keywords()` · `experiments/results/vector_cache/*.npz`, git-ignored · `experiments/results/code_retrieval_{UTC` `time}.md`, git-ignored · `experiments/query_rewrite.py` `rewrite_queries()`: English text + code keywords, one call per requirement text; `QueryRewrite`, `ask_for_query_rewrite()` and `make_search_query()` from src/ · `prompts/rewrite_query/v1.md` + `ask_with_accounting()` · `experiments/results/query_rewrites.jsonl`, git-ignored · `experiments/retrieval_models.py` `VoyageEmbedder` from src (voyage:voyage-code-4, voyage:voyage-4), `InstructedQueryEmbedder` (Qwen3-Embedding task line), `VoyageReranker` (voyage:rerank-3), `rerank_top()` · Voyage AI embeddings and rerank API · `experiments/results/rerank_scores/*.jsonl`, git-ignored · `experiments/json_lines.py` `read_json_lines()`: a cut line is skipped with a warning, also one cut inside a multi-byte letter (errors=replace); `append_json_line()`: a cut line is ended first | same pairs and chunks as (`chunk_item_codebases`) → What a missed piece of code costs<br>`compute_exact_interval()`<br>vectors keyed by model, revision, kind, run settings and text SHA-256; saved every 100 texts, replaced in one step; a rerun embeds only new texts<br>keyed by model, prompt version and text; a local-only run reads only these<br>httpx POST, `PRDRIFT_VOYAGE_API_KEY`, one shared pacer per account tier (free or tier-1)<br>scores keyed by reranker, its settings, query and chunk; each with its seconds, for the reranker time in the report<br>held-out pairs (`--pairs`): items of the frozen copy `local/slova` → Code of another project |
| **Code of another project** | `experiments/codebase_pool.py` `chunk_frozen_copy()`: every listed file, SHA-256 checked · `experiments/data/heldout_b_slova_pairs.json` · `data/heldout_b/slova/`, git-ignored | reads, stops on a changed SHA-256 |
| **Look at the GitHub API** | `experiments/github_api_probe.py` `owner/repo` `pr_number` `--max-files`; no token; PR + files (100 per page), rate limit, `CodeChange` from patch fields · GitHub REST API | httpx GET |
| **Compare the two PRD files** | `scripts/check_docs_sync.py` · `docs/PRD.md` ↔ `docs/PRD.ru.md` | compares |
| **Download the grammars** | `scripts/download_grammars.py` after uv sync and in CI · `download_grammars()` `GRAMMAR_LANGUAGES` · user cache of tree-sitter-language-pack | sha256 against a broken download; version pinned in uv.lock |
| **Look at the search of one PR** | `scripts/select_pull_request_code.py` `--repo` `--base` `--head` `--requirements` (one a line, utf-8-sig); manual check, prints places and scores, no code; bad input: one line, exit code 1 · `get_code_change()` + `read_file_at_commit()` + `chunk_pull_request()` + `select_code_for_requirements()` | — |

</details>

## Code search in a large pull request

Files: `adapters/retrieval/tree_sitter_chunker.py` and `factory.py`, `application/pull_request_chunks.py`,
`search_queries.py` and `code_selection.py` (PRD F-10, ADR-0025). Used only when the diff of a pull request is over 200 000 characters. The code and its vectors live in memory for one run.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    k_files(["Changed files at<br/>the newest commit"]) --> k_mask["Mask secrets"]
    k_mask --> k_cut["Cut into functions,<br/>or windows of lines"]
    k_cut --> k_index["Turn each piece<br/>into a vector"]
    k_req(["Requirement"]) --> k_query["Search text: English<br/>and code words"]
    k_query --> k_find["Find the 20<br/>nearest pieces"]
    k_index --> k_find
    k_find --> k_out(["Code for the check<br/>of this requirement"])
```

<details>
<summary>When it goes another way (1 cases)</summary>

| At | When | What happens |
|---|---|---|
| Find the nearest pieces | rewrite or embedder failed | `CodeSearchError`: one line; the run fails, no fallback |

</details>

<details>
<summary>The code behind each step</summary>

| Step | Code and details | Next, when |
|---|---|---|
| **Changed files** | `parse_unified_diff(diff)` `domain/diff.py`: `ChangedFile`, `changed_line_ranges` of the head version · `chunk_pull_request()` → `ChunkedPullRequest` only the files given (the caller has applied the noise filter); secret store (`is_secret_store_change()`): never read; deleted, binary, missing, unusable, NUL: skipped; `mask_secrets()` on the text before the cut, `masked_secret_counts` per kind (whole file) | `HeadFileReader`: text at the head commit → Cut the code |
| **Cut the code** | `chunk_source_file`(path, text) `CodeChunker` port · `detect_language_from_path()` in `DEFINITION_KINDS`? · `load_cached_grammar()` cache only, no network · `Parser.parse()` syntax error? · `find_definitions()` classes searched, functions not · `group_lines_by_owner()` innermost definition per line · `split_into_line_windows()` 60 lines, 10 overlap · `split_long_chunks()` at most 4000 characters, name kept; with `max_search_text_bytes`: search text (path :: symbol line + code) within the bytes · list of `CodeChunk` | yes<br>found<br>no<br>no<br>missing: WARNING once<br>yes |
| **Mark what the PR changed** | `mark_changed_chunks()` `PullRequestChunk.has_changed_lines` | — |
| **Choose the embedding model** | `PRDRIFT_CODE_SEARCH_MODE`: free or paid `make_search_embedders()`, no fallback; `check_code_search_settings()` at server start · `SearchEmbedders`: query + passage, one model · Qwen3-Embedding-0.6B on Cloudflare Workers AI `CloudflareEmbedder(QWEN3_ON_CLOUDFLARE)`, 8,192 bytes a text · voyage-4 at Voyage AI `VoyageEmbedder`, `PRDRIFT_VOYAGE_API_KEY`, tier-1 pacer | each role wrapped → Account for embeddings<br>free (default)<br>paid, off by default |
| **Account for embeddings** | `accounting.py` `AccountedEmbedder`: the embedder of one run · ledger: `data/ledger.jsonl` or `llm_calls` | the passage embedder → Vectors<br>`write_ledger_entry()`: one entry per run, `call_kind` embedding |
| **Vectors** | `embed_pull_request_chunks()` search text: path :: symbol line + code; each distinct text once, 32 per `embed()` call, `check_vectors()` per batch · `PullRequestCodeIndex` in memory, never stored (OQ-11) keeps its `model_name`; `find_nearest()`: a question of another model refused, `rank_by_similarity()`, changed chunks win ties | `find_nearest`(query, k): stable, changed chunks win ties; no score threshold → Find the nearest pieces |
| **Search text** | `SearchQueryMaker.make_search_queries()` each distinct requirement text once · `SearchQueryCache`: `data/search_queries/{key}.json` or table `search_queries` (upsert); damaged = miss; a failed save is logged · LLM: English text + 3-8 code keywords | `make_search_query_key()`: text, prompt version, provider, model; `tenant_id` on every call<br>miss: `ask_for_query_rewrite()` `prompts/rewrite_query/v1`, `ask_with_accounting()` |
| **Find the nearest pieces** | `PullRequestCodeSearch.select_code()` (`select_code_for_requirements()` wraps it) no chunks or no requirements: no call; queries first, then the chunks, embedded once per run for every document; k = `PRDRIFT_CHUNKS_PER_REQUIREMENT` (20), 1 to 45 · `CodeSelection`: `FoundChunk` list per `req_id` + `model_name`; `make_selection_record()`: chunk hash, path, lines, score, no code | passage embedder → Vectors<br>query embedder: distinct queries once; `fit_query_to_embedder()`: a query over `max_text_bytes` is cut between characters, WARNING with sizes → Choose the embedding model |

</details>

## Rules that no diagram shows

<details>
<summary>20 rules, by topic</summary>

| Topic | Rule |
|---|---|
| Decisions | `/drift approve` and `/drift reject` are answered in the PR also when a push arrives during the check or the run fails (`publish_decision_answer()`). A run that stops before the command says that nothing is decided (`COMMAND_NOT_REACHED_MESSAGE`). |
| Decisions | A decision (`accepted` or `not_a_requirement`) is stored per document, `quote_key` and content hash in `requirement_decisions`, INSERT only; the latest one counts. |
| Decisions | A card key in the branch replaces the documents linked by paths; the comment names them as not checked (`SKIPPED_DOCUMENTS_NOTE`, R-17). |
| Checklist | `build_checks_comment()` calls `build_checklist_sections()` after the checks, only with a run history (Postgres) and a document that keeps decisions. The status shown follows the feature state (ADR-0016): a `DONE` or `CONTRADICTED` beats any other status, also a newer one (`ChecklistItem`). |
| Checklist | The checklist stands between `CHECKLIST_START_MARKER` and `CHECKLIST_END_MARKER`. `make_result_fingerprint()` drops the text between them, so a change made only by another PR updates the comment in place. In a comment over the limit the checklist is replaced by a short note first. |
| Comment | The fingerprint is the sha256 of the comment without run id and cost; `publish_pull_request_comment()` compares it with the stored one (ADR-0020). |
| Comment | The footer shows the cost of the LLM calls only (`compute_run_cost()`), so a free provider is never shown as $0.0000; the cost of embeddings stands after it. The stored cost of the run counts every ledger entry. |
| Ledger | `prdrift ledger` prints embeddings on lines of their own; `prdrift check` does it with `format_embedding_summary()` ("tokens not counted" for the local model, "(estimated)" for an estimate). |
| Large PR | `RETRIEVED_CODE_PROMPT_VERSION` is the prompt for one requirement on retrieved code. Each answer is cached on its own, so a run sent again pays only for the failed calls. |
| Unread files | `find_unread_files()` keeps only dropped files that may hold a feature (`EVIDENCE_DROP_REASONS`: `ignored_path`, `binary_file`, `serialized_asset`, `no_patch`, `unreadable_at_head`). A lock file or generated output does not count, so such a PR still reports `MISSING`. |
| Quotes | `is_code_quote_in_diff()` accepts a quote of several lines when they stand in order inside one file; lines in the middle may be left out or written as `...`. |
| Documents | Only the latest version of a document is reused: the bytes of an older version (a reverted PRD) become a new version (`find_latest_snapshot_row()`). |
| Documents | `save_ingest_result()` tries once more only after a conflict on `PARALLEL_SAVE_CONSTRAINTS` (`find_constraint_name()`); any other `IntegrityError` is raised at once. |
| Documents | `find_heading_levels()` reads no headings inside a code block. `cut_into_sections()` is kept for the planned re-extraction of changed sections. |
| Jira card | Text that starts like a heading or a code fence gets a backslash (`escape_line_starts()`), and a code block gets a longer fence (`choose_code_fence()`), so neither ends the "Done when" section. |
| Jira card | `PRDRIFT_JIRA_BASE_URL` (https only), `PRDRIFT_JIRA_EMAIL` and `PRDRIFT_JIRA_API_TOKEN` are needed together: with none the server runs without Jira (`get_tracker_task_reader()` gives `None`), a partial login stops it at start. `load_linked_task()` reads the card before any model call. |
| Locks | A wait over the limit is a `TimeoutError` in both locks (Postgres raises `LockNotAvailable`). `PostgresPullRequestLock` uses a connection of its own, outside the pool of the stores. |
| Files on disk | `write_text_atomically()` removes its temporary file when the replacement fails. |
| Settings | Cloudflare needs `PRDRIFT_CLOUDFLARE_API_TOKEN` and `PRDRIFT_CLOUDFLARE_ACCOUNT_ID`; the account id goes only into the URL. `read_error_message()` shortens a server error to the server's own text. |
| Prompts | `get_prompt_path()` finds the file of a prompt version. A grammar is read only from the local cache (`language_cache_only()`), and a missing one is one WARNING per language. |

</details>

## Files

<details>
<summary>What each file holds, tests included</summary>

| File | Role |
|---|---|
| `src/prdrift/config.py` | LLM provider (`PRDRIFT_LLM_PROVIDER`, checked by the factory), LLM timeout (`PRDRIFT_LLM_TIMEOUT_SECONDS`, `read_llm_timeout_seconds()`, connect limit `LLM_CONNECT_TIMEOUT_SECONDS`), GitHub secrets (`GITHUB_WEBHOOK_SECRET`, `GITHUB_TOKEN`; empty = not set), database URL (`DATABASE_URL`, `read_database_url()`: missing or `{password}` placeholder → error), Jira (`JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`; `read_jira_settings()` → `JiraSettings` with the token as `SecretStr`: a missing one is named, an address that is not https or holds a login is refused), run mode (`PRDRIFT_ENV`), storage (`PRDRIFT_STORAGE`: `files` or `postgres`, anything else stops the program at import), `DATA_DIR`, `configure_logging()`; `read_optional_jira_settings()` (`None` when none of the three is set); `.prdrift.yml`: `RepositoryConfig` (+ `DocumentMapping`: exactly one of `document` and `prd`, `Triggers`, `JiraLink`: the `jira: {project}` whose keys a branch may name), `check_document_name()` (also used by `prdrift ingest --name`), `parse_repository_config()` (text from any source), `load_repository_config()` (from disk), `check_repository_path()` (also used by `GitHubClient.get_file_text()`), `refuse_aliases_and_deep_nesting()`, `refuse_duplicate_keys()`, `RepositoryConfigError`; `PRDRIFT_CODE_SEARCH_MODE` through `read_code_search_mode()` (`free` or `paid`, ADR-0025); `PRDRIFT_CHUNKS_PER_REQUIREMENT` through `read_chunks_per_requirement()` (ASCII digits, 1 to `MAX_CHUNKS_PER_REQUIREMENT` = 45, default 20, ADR-0025 decision 5) |
| `src/prdrift/application/llm_client.py` | `LLMClient` protocol (abstract `ask_for_json`), `LLMAnswer` (with served model and cache tokens), `LLMResponseError` (keeps the unusable answer), `LLMProviderError` (with `retry_after_seconds`), `LLMTimeoutError` (its temporary subclass for a slow provider), `describe_llm_failure()` (why a call failed in our own words, for a PR comment or an API answer), `parse_retry_after()` |
| `src/prdrift/application/diff_source.py` | `DiffSource` protocol (abstract `get_pull_request_change`, `get_pull_request_refs` → `PullRequestRefs`, `list_pull_request_files` → `PullRequestFiles`, `get_pull_request_head_sha`, `get_branch_head_sha`); code host errors `CodeHostError` → `CodeHostSetupError`, `CodeHostTemporaryError` (`retry_at`), `UnusableFileError` (the file exists but cannot be used; the only one that the webhook turns into a problem comment), `DiffTooLargeError` (caught by `read_pull_request_diff()`, which then assembles the diff) |
| `src/prdrift/application/pull_request_diff.py` | `read_pull_request_diff(diff_source, repository, number, ignored_paths)` → `PullRequestDiff` (`code_change` with the filtered diff and every listed path, `filtered_files`): one request without `ignored_paths`, the refs and the file list on `406` or with `ignored_paths`; logs kept and dropped counts (INFO) and each dropped file with its reason (DEBUG); `NothingToCheckError` and `describe_nothing_to_check()` (up to 10 dropped files named, the rest and the unlisted ones counted, with `domain/diff.py` `name_dropped_files()` and `describe_unlisted_files()`) |
| `src/prdrift/application/publisher.py` | `Publisher` protocol (abstract `publish_pull_request_comment(repository, number, body, *, result_fingerprint, stored_comment)`, returns the `PullRequestComment` the body is in now), `PullRequestCommentStore` protocol (`load_comment`, `save_comment`, both take `tenant_id`; a failed save raises `StorageWriteError`), `PullRequestComment` (REST id, GraphQL `node_id`, result fingerprint; ADR-0020) |
| `src/prdrift/application/run_history.py` | `RunHistory` protocol (`save_run`, `save_merge`, both take `tenant_id`; a failed write raises `StorageWriteError`), `RunProgress` (filled during a run; `ledger_entries` = its LLM and embedding entries; `base_sha` is the commit the config and the PRDs were read at; `note_code_change()` keeps the diff's sha256 and size, never the diff; `note_secret_filter()` keeps the masked counts per kind, never a value; `add_document_check()` keeps one check per set), `RunRecord`, `DocumentCheckRecord`, `PullRequestMerge`, `RunOutcome`, `RunTrigger` (ADR-0016); `load_latest_statuses(tenant_id, document, up_to_version)` gives the `JudgedStatus` items of the living checklist (from the newest run of each PR: per requirement id the two latest decisive and the two latest other statuses); `DocumentCheckRecord.code_selection` (by req_id, `SelectedChunkRecord` list, `None` for a whole-diff check), `RunProgress.check_prompt_version` (v5 over the cap) and `error_type` (a failure that still published its comment) |
| `src/prdrift/application/webhook_events.py` | Pydantic models of the GitHub payload fields PRDrift reads (`repository.id` keys the repository row, `comment.user.login` decides with `/drift approve` and `/drift reject`, `merged`, `merged_at`, `merge_commit_sha` of a closed PR); a module of its own so that `triggers.py` and `ingest_webhook.py` do not import each other |
| `src/prdrift/application/ingest_webhook.py` | `verify_github_signature()`, `process_pull_request_event()` (Flow D), `make_check_cache_key()`, `load_registered_documents()` (every `document:` entry before any LLM call), `choose_requirements_for_check()` (the accepted requirements of the newest version), `choose_unapproved_requirements()` (file storage: every requirement with its quote in the PRD), a `DecisionError` of a decision command shown as "Nothing decided" above the check, `store_linked_documents()` (every `prd:` file read and stored before any LLM call), `ingest_repository_document()` (the stored copy of a `prd:` file as a document of its repository), `load_task_snapshot()` + `ingest_task_document()` (the PR's Jira card as `jira:{KEY}`), `choose_ingested_requirements()` (shared by both), `DocumentRequirements` (with the stored set id and the card key), `WebhookStorage` (snapshot store, snapshot readers, a plain function for the PRD copies, the `CheckCache`, the `Ledger`, the `PullRequestLock`, the `RunHistory` or `None`, and `code_search`: `CodeSearchTools`), `check_document()` (`CodeToCheck` = `FilteredDiff` or `RetrievedCodeCheck`) + `check_whole_diff()`, `summarize_retrieved_code_check()`, `make_head_file_reader()`, `choose_check_prompt_version()`, `PlannedComment` (`is_problem`, `is_failure`) + `has_head_moved()` (no stale comment), `check_and_publish()` (the run under the lock, returns its outcome), `make_run_record()`, `save_run_record()`, `name_run_trigger()`, `read_pull_request_merge()` |
| `src/prdrift/application/check_cache.py` | `CheckCache` protocol (`load_check_result`, `save_check_result`, both take `tenant_id`; a save that fails raises `StorageWriteError`), `CheckCacheKey` (the key and its parts for the Postgres columns), `make_requirements_hash()`, `make_check_cache_key()` (tenant inside the key) |
| `src/prdrift/application/storage_errors.py` | `StorageWriteError`: a ledger entry or cache entry could not be written; every adapter turns its own error into it, and `application/` logs it and goes on |
| `src/prdrift/application/requirement_decisions.py` | `decide_from_comment()` (`/drift approve`, `/drift reject`: the name from `.prdrift.yml` or `jira:{KEY}` of the branch's card, `find_document_to_decide()`, ids of the newest version, decisions stored under the comment author; an id with this decision already is skipped; accepting an ungrounded one is refused), `DecisionError`, `review_newest_version()`, `choose_decided_requirements()`, `describe_decision()` (ADR-0018) |
| `src/prdrift/application/snapshot_store.py` | `SnapshotStore` protocol (`find_snapshot_by_source_hash` and `load_requirements` search the whole tenant, `save_ingest_result` stores under one `DocumentKey`, `load_document_review` gives the newest set and every decision, `load_document_version` the last set of one version and the decisions up to it, `save_requirement_decisions` stores decisions; every method takes `tenant_id`; `keeps_approvals`), `ExtractionKey`, `RequirementSet`, `RepositoryKey`, `DocumentKey`, `DecisionSource`, `StoredRequirementSet`, `DocumentReviewState` |
| `src/prdrift/application/code_chunker.py` | `CodeChunker` port: a function (path, text) → `list[CodeChunk]`, so the application never sees tree-sitter |
| `src/prdrift/application/pull_request_chunks.py` | `chunk_pull_request()` → `ChunkedPullRequest` (`pull_request_chunks`, `masked_secret_counts` per kind, counted in the whole file, `unread_files`: the files gone, unusable (also a path we do not read, such as `a:notes.py`) or holding a NUL at the head, as `DroppedFile` with reason `unreadable_at_head`, so the check gives NOT_VERIFIED, not MISSING, for what they may hold) (the changed files given, read at the head through a `HeadFileReader`; deleted and binary files skipped, `has_text_to_chunk()`, `read_head_text()`; never an error; a secret store is never read, the others are masked before the cut and the counts logged), `embed_pull_request_chunks()` (each chunk as its search text `path :: symbol` + code, distinct texts once, `DEFAULT_EMBEDDING_BATCH_SIZE` = 32), `PullRequestCodeIndex` (in memory only, OQ-11; keeps the `model_name` of its vectors; `find_nearest(query_vector, limit, query_model_name)` refuses a question of another model, since Qwen3 and voyage-4 are both 1024 numbers; changed chunks first on ties), `FoundChunk` |
| `src/prdrift/application/search_queries.py` | `SearchQueryCache` protocol (`load_query_rewrite`, `save_query_rewrite`, both take `tenant_id`; a damaged entry is a miss, a failed save raises `StorageWriteError`), `QueryRewrite` (`english_text`, `keywords`), `SearchQueryKey` + `make_search_query_key()` (sha256 of a JSON list: requirement text, prompt version, provider, model), `make_search_query()` (English text, keywords on a second line), `ask_for_query_rewrite()` (`rewrite_query/v1`, the requirement's closing tag neutralised, `ask_with_accounting()`), `SearchQueryMaker` (tenant, cache, LLM client, run id, ledger, run entries; `make_search_queries()`: each distinct text once, a failed save logged), `CodeSearchError` (one line; a failed rewrite call: provider error, cut answer, `ValidationError`; a setup error such as a paid model without a price is raised as it is), `make_short_reason()` |
| `src/prdrift/application/retrieved_code.py` | `CodeSearchTools` (search query cache, `make_search_embedders` called only for a PR over the cap, `SizedCodeChunker`, k), `RetrievedCodeCheck` (one run: `get_code_search()` makes the `AccountedEmbedder` pair and chunks the kept files on first use, a `ValueError` of the factory, or of a paid model without a price, becomes `CodeSearchError(SEARCH_NOT_SET_UP_MESSAGE)`; `check_requirements()` → `RetrievedCodeResult` (statuses in requirement order, reviewer-text reports once, joined cache key, `from_cache`, selection record); `check_one_requirement()` (cache or one `check_pr` v5 call; no chunks: `NO_CODE_REASON` MISSING); `secret_store_paths`, `masked_secret_counts`, `made_call_count`, `cached_answer_count`; `close()` once: embedding ledger entries, each on its own, then embedders closed; a failure of either is only logged), `order_for_reading()` (file and line order), `choose_reviewer_text_reports()`, `join_cache_keys()` |
| `src/prdrift/application/code_selection.py` | `select_code_for_requirements(requirements, pull_request_chunks, search_embedders, search_query_maker, chunks_per_requirement)` → `CodeSelection` (`found_chunks_by_requirement` by req_id, `model_name`), a wrapper of `PullRequestCodeSearch` (the chunks of one PR searched for one list or several; the search queries first, the chunks embedded on the first list that needs them, once per run): no requirements or no chunks = no call; chunks by the passage embedder (`embed_chunks_for_search()`), distinct queries by the query embedder (`embed_search_queries()`; a query over the embedder's `max_text_bytes` is cut by `fit_query_to_embedder()` with a WARNING, so a long cached answer cannot fail every later run), `find_nearest()` per requirement; an embedder error (`EmbeddingServiceError`, `BadVectorError`, `VectorSizeError`) becomes `CodeSearchError`; `hash_chunk()` (sha256 of the search text), `SelectedChunkRecord` + `make_chunk_record()` + `make_selection_record()` (hash, path, lines, changed mark, score; never code, NFR-7); no similarity threshold |
| `src/prdrift/domain/secret_filter.py` | `is_secret_store_path()` (file name, any folder, case-insensitive; `.env.example`, `.env.sample`, `.env.template` are not secret stores), `mask_secrets()` → `MaskedText` (`text`, `masked_counts` per `SecretKind`, `masked_total`): private key blocks one marker per line (indent and diff marker kept; a block closed by a bare END line is masked whole; without one, only the lines that look like key content are masked and the one right below them, up to the next `diff --git` or `@@` line, so code that only mentions a BEGIN marker stays), then `VALUE_PATTERNS` in order (AWS key id, AWS secret key after its name, GitHub, Slack, Stripe live, Google, Anthropic before OpenAI, Groq, Hugging Face, JWT; a `-` before a value does not protect it, it is the marker of a removed diff line). `filter_diff()` → `FilteredDiff` (`text`, `masked_counts`, `secret_store_paths`, `kept_file_count`): drops the sections of secret stores, keeps every other byte, masks the rest; a filtered diff filters to itself. `is_secret_store_change()` checks the new and the previous path. Pure; called by `check_pr()`, `ingest_webhook.py` and `pull_request_chunks.py` |
| `src/prdrift/domain/diff.py` | `parse_unified_diff()` → `ChangedFile` (path, `previous_path`, `change_kind`, `is_binary`, `changed_line_ranges`, `patch` from the first `@@` line, `None` = never read), `find_changed_line_ranges()` (hunks of one patch), `unquote_git_path()`; `PullRequestFiles` (listed files + the PR's own file count); the noise filter of ADR-0015: `filter_changed_files(changed_files, ignored_paths, total_file_count)` → `FilteredFiles` (`kept_files`, `dropped_files` as `DroppedFile` with a `DropReason`, `unlisted_file_count`), `find_drop_reason()` (`ignored_path` first, then `find_noise_reason()` by name: lock, generated (minified JS/CSS, source maps, protobuf for Python, Go, C++, Swift, Dart codegen, C# from XAML; WinForms `.designer.cs` kept, it holds the drawn form), binary, serialized asset; `.asset` and `.json` kept; then the binary flag, `no_patch`, and `no_changed_lines` for a modified or renamed file with neither hunks nor changed lines; added and deleted files stay), `matches_any_pattern()` (also used by `link_pull_request.py`); `name_dropped_files()` (up to `MAX_NAMED_DROPPED_FILES` = 10 with their reasons, then "and N more") and `describe_unlisted_files()` for the PR comment; `assemble_unified_diff()` joins kept files into one diff (`format_file_section()`: header, `new file mode` / `deleted file mode` 100644 or `rename from` / `rename to`, `---` / `+++`, the patch; no `index` lines), `quote_git_path()` (quotes only a path with a quote, a backslash or a control character); called by `pull_request_diff.py` |
| `src/prdrift/application/embedder.py` | `Embedder` protocol (`provider`, `model_name`, `max_text_bytes` (default `None`), `model_revision`, `vector_size`, `embed()`), `TextRole` (query or passage), `SearchEmbedders` (the query and passage embedder of one search; two models are refused), `check_vectors()` (count, size, NaN / Inf; `BadVectorError`), `cosine_similarity()` and `rank_by_similarity()` on NumPy (zero vector = 0.0, stable order), `VectorSizeError`, `EmbeddingsNotInstalledError`, `EmbeddingServiceError` (a remote embedder gave no vectors) + `make_one_line()` (a service's error text on one line, at most `MAX_ERROR_TEXT_CHARACTERS` = 200; used by both remote adapters), `embed_and_count()` (default: token count unknown) → `EmbeddedTexts` with `EmbeddingUsage`, `count_texts_to_embed()` |
| `src/prdrift/adapters/storage/factory.py` | `make_snapshot_store()`, `make_check_cache()`, `make_search_query_cache()`, `make_ledger()`, `make_delivery_log()`, `make_pull_request_comment_store()`, `make_run_history()` (`None` for files), `make_pull_request_lock()` (`get_lock_engine()`: a second engine with `NullPool` for the PR and document locks): the file or the Postgres version, by `PRDRIFT_STORAGE` (`is_postgres_storage()` refuses an unknown name); `DeliveryLog` protocol (`remember_delivery()` claims, `finish_delivery()` marks done or failed; only the webhook route uses it); `get_database_engine()`: one engine per URL for the process (`lru_cache`, 5 s connect timeout), `connect_to_database()` fails fast without `PRDRIFT_DATABASE_URL` |
| `src/prdrift/adapters/storage/postgres_records.py` | `PostgresLedger` (`append_entry()`: one INSERT; `sum_by_model()`: `COUNT`, `COUNT ... FILTER`, `SUM`, `percentile_cont(0.5)` per provider + model; `import_entries()`: `itertools.batched()` by 500, lines whose tenant, run, end time and prompt hash are stored already are skipped), `PostgresSearchQueryCache` (load = one SELECT, a row that breaks `QueryRewrite` is a logged miss; save = upsert on (`tenant_id`, `query_key`), `SQLAlchemyError` → `StorageWriteError`), `PostgresCheckCache` (load = `UPDATE ... RETURNING`, save = upsert), `PostgresDeliveryLog` (`remember_delivery()`: one `INSERT ... ON CONFLICT DO UPDATE ... WHERE` claimable `RETURNING`; `finish_delivery()`: one UPDATE, a database error raises `StorageWriteError`; `delete_old_deliveries()` after 30 days), `PostgresPullRequestCommentStore` (load joins `repositories` by host + `external_id`; save creates the repository row if new and upserts the PR's row in one transaction), `PostgresRunHistory` (`save_run()`: repository row, the run, each document check and its statuses in one transaction, `insert_document_check()` finds each status's requirement by `req_id` in the checked set; `save_merge()`: `ON CONFLICT DO NOTHING RETURNING`, False for a merge stored before; `load_latest_statuses()` runs `make_latest_statuses_query()`: one SELECT over statuses, requirements, document checks, runs, sets and snapshots with two `row_number()` steps, per (`req_id`, repository, PR) and then per (`req_id`, decisive), published runs with a PR only, versions up to N, LEFT JOIN `pull_request_merges` for `is_merged`); every method opens and closes its own Session |
| `src/prdrift/adapters/documents/snapshot_readers.py` | `SNAPSHOT_READERS`: `.docx` and `.md` reader, passed into `ingest_document()` by the entry points |
| `src/prdrift/adapters/storage/postgres.py` | `Base` (naming convention, `str` → `text`, `datetime` → `timestamptz`), the table classes `TenantRow`, `RepositoryRow`, `SourceDocumentRow`, `SnapshotRow`, `RequirementSetRow`, `RequirementRow`, `RequirementDecisionRow`, `LlmCallRow`, `WebhookDeliveryRow`, `CheckCacheRow`, `SearchQueryRow`, `PullRequestCommentRow`, `AnalysisRunRow`, `RunDocumentCheckRow`, `RequirementStatusRow` (two keys that share `requirement_set_id`, so a status names only a requirement of the checked set), `PullRequestMergeRow`, `make_git_sha_check()`, `save_repository_row()` (repository row by host + `external_id` with `ON CONFLICT DO UPDATE` inside its own tenant; shared with the comment store), and `PostgresSnapshotStore` ( document by registered name or by repository + path with `ON CONFLICT DO NOTHING` + `FOR UPDATE`, one partial unique index each; the document's latest version looked up again under that lock and reused only when it is the same file (older bytes again are a new version), next `version_number`, the stored set returned when the same extraction is saved again, ids carried over from the accepted requirements first and then the last stored set, next free number = max(counter, highest used + 1), counter raised; one transaction per save (`save_ingest_rows()`), tried once more after a unique conflict so the stored rows are returned; `load_document_review()`: newest set of a registered name or of a repository path, with snapshot and version, and every decision oldest first; `load_document_version()`: the last set of one version, and the decisions on sets of that version or older (`load_decisions(up_to_version=)`); `make_document_id_query()`: the document's id by name or repository path, also a subquery of the run history; `save_requirement_decisions()`: INSERT of one row per decision under the set's document, in one transaction). Used by the store factory, `alembic/env.py` and the tests (`tests/integration/test_postgres_snapshot_store.py`) |
| `alembic/env.py`, `alembic/versions/0001_*.py` … `0015_*.py` | Migrations: the URL from `config.read_database_url()`, `target_metadata = Base.metadata`; a missing URL and a failed connect (`describe_connect_error()`: database refused, or no answer within the connect timeout) end as one `CommandError`, so the CLI prints one `FAILED:` line without the URL; revision `0001` = the six tables + seed tenant `local`, `downgrade()` drops them; `0002` = table `requirement_decisions`, the set approval columns, CHECK and index of `0001` dropped; `0003` = `llm_calls`, `webhook_deliveries`, `check_cache` (draft §2.10–§2.12); `0004` = `pull_request_comments` (draft §2.14, ADR-0020); `0005` = `analysis_runs`, `run_document_checks`, `requirement_statuses`, `pull_request_merges` (draft §2.7–§2.9, §2.16); `0006` = `status` and `updated_at` of `webhook_deliveries`, old rows filled as `done`, then NOT NULL and a CHECK; `0007` = `jira` in the CHECK lists of `source_documents.kind` and `snapshots.source_kind`; `0008` = `snapshot_sections` (pgvector); `0009` = `call_kind` (default `llm`, CHECK), `text_count` and `token_count_note` of `llm_calls`, the embedding rows deleted on downgrade; `0011` = `NOT_VERIFIED` in the CHECK of `requirement_statuses.status`. `tests/unit/test_postgres_tables.py` compares their offline SQL (CREATE TABLE, then every ALTER TABLE ... CONSTRAINT, ADD COLUMN, SET NOT NULL or DROP COLUMN and every DROP INDEX in order) with the models; on a real database (`tests/integration/conftest.py`: one upgrade per run, a rolled-back transaction per test; in CI a service container) `test_postgres_migrations.py` checks upgrade, schema and downgrade, `test_postgres_constraints.py` every key and check of the six tables; revision `0013` = the table `search_queries` (key `tenant_id`, `query_key` with a sha256 CHECK), `0014` = the nullable JSONB column `run_document_checks.code_selection` (the chunks of each requirement of a check on retrieved code), `0015` = drops `snapshot_sections` (the PRD section vectors had no reader; the pgvector extension stays) |
| `src/prdrift/application/pull_request_lock.py` | `PullRequestLock` protocol (`hold(key)`, a context manager that waits, holds and releases also on an error), `PullRequestLockKey` (tenant, GitHub repository id, PR number), `DocumentLockKey` (tenant, `DocumentKey`; lock text starts with `document:` and names the repository by host id), `SourceLockKey` (tenant, sha256 of the source bytes; lock text starts with `source:`), `LockKey` (any of the three; each gives `make_lock_text()` and `describe()`), `MAX_LOCK_WAIT_SECONDS` (30 minutes) |
| `src/prdrift/adapters/storage/pull_request_locks.py` | `InProcessPullRequestLock` (a `threading.Lock` per PR or document key, `acquire(blocking=False)` first, then `acquire(timeout=...)`), `log_waiting_run()`, `PostgresPullRequestLock` (`engine.connect()` of its own; one short transaction with `pg_try_advisory_lock`, then `SET LOCAL lock_timeout` and `pg_advisory_lock`, so no transaction stays open while held; `release_advisory_lock()` in `finally`, a failed unlock invalidates the connection and the run goes on), `make_advisory_lock_id()` (first 8 bytes of a sha256 of the key's lock text, signed) |
| `src/prdrift/adapters/storage/delivery_status.py` | `DeliveryStatus` (`received`, `done`, `failed`), `FinishedDeliveryStatus`, `STALE_DELIVERY_AFTER` (15 minutes), `DELIVERY_HEARTBEAT` (5 minutes, the refresh of a live run): shared by the file and the table delivery log |
| `src/prdrift/adapters/storage/local_files.py` | snapshots, requirements, `save_source_document()` (created once, never replaced: `write_text_once()`), `remember_delivery()` and `finish_delivery()` (`SeenDelivery` lines with status and time, a line without status = `done`, `is_delivery_claimable()`, one `DELIVERIES_FILE_LOCK`), exact cache, `FileSearchQueryCache` (one JSON file per key under `data/search_queries/`, a damaged file is a logged miss, only the local tenant); `LocalFileStore` wraps them as the file `SnapshotStore` (plus a bound method for the PRD copies), `FileCheckCache` as the file `CheckCache` (an `OSError` becomes `StorageWriteError`), `FileDeliveryLog` for the webhook route, `FilePullRequestCommentStore` (one JSON file per PR, a damaged file is a logged miss); all refuse any tenant but `local` (`refuse_other_tenant()`); it keeps no documents and no approvals (`keeps_approvals = False`), so `load_document_review()` and `load_document_version()` find none and log that Postgres is needed and `save_requirement_decisions()` raises; every write is atomic, with a temporary file of its own and no newline translation |
| `src/prdrift/application/task_documents.py` | `TrackerTask` (key, summary, ADF description), `TrackerError`, `MissingDoneWhenError`, `JIRA_ISSUE_KEY_PATTERN` + `check_jira_issue_key()`, `make_jira_document_name()` (`jira:{KEY}`), `TaskReader` (the function type Flow D gets), `cut_done_when_text()`, `build_task_snapshot()` (F-05; comments of a card are not read) |
| `src/prdrift/domain/code_chunks.py` | `PullRequestChunk` (a chunk + `has_changed_lines`), `mark_changed_chunks()`, `overlaps_line_ranges()`, `CodeChunk` (path, symbol name with its classes, kind `function` / `method` / `class` / `top_level` / `window`, lines from 1, text), `split_into_lines()` (`\r\n` → `\n`, only `\n` ends a line), `format_chunks_as_diff()` (chunks as new files with path and first line, the form the retrieval gate's judge measured; also used by `experiments/miss_cost.py`), `split_into_line_windows()`, `split_long_chunk()` + `split_long_chunks()` (characters, and with `max_search_text_bytes` the UTF-8 bytes of the search text; `cut_line()` cuts a too-long line between characters), `make_search_header()` (`path :: symbol`, at most `MAX_SEARCH_HEADER_CHARACTERS` = 300) + `make_search_text()`, `count_utf8_bytes()`, `cut_to_utf8_bytes()` (the longest start within a byte limit, cut between characters), `trim_blank_lines()`, `has_letter_or_digit()` |
| `src/prdrift/domain/task_text.py` | `convert_adf_to_markdown()` (ADF → Markdown, pure, never an error on a node it does not know), `collect_plain_text()`, `find_done_when_sections()` (heading in any case, bold or with a colon) |
| `src/prdrift/adapters/trackers/jira.py` | `JiraClient.read_task()`: one GET of the two fields, Basic auth, 20 s timeout (10 s to connect), `raise_for_error_status()` and `read_task_fields()` turn every failure into one `TrackerError` line; `read_jira_task(settings, key)`: one card with a client of its own (the CLI and Flow D); read only |
| `src/prdrift/adapters/retrieval/sentence_transformers_embedder.py` | `SentenceTransformersEmbedder` (`Embedder`): `PRDRIFT_EMBEDDING_MODEL` (default in `config.py`) on the CPU, loaded once on the first text through `load_sentence_transformer()` (import inside, `EmbeddingsNotInstalledError` without the `embeddings` group; `find_current_revision()` gives the commit hash first, and exactly that one is loaded; one load for all threads, under a lock); distinct texts encoded once as unit vectors, blank texts get zero vectors, E5 models get the `query: ` / `passage: ` prefix of the `text_role`; `model_revision` asks only the Hub or its cache until the model is loaded; called by the experiments only, never by a flow |
| `src/prdrift/adapters/retrieval/tree_sitter_chunker.py` | `chunk_source_file()` (the default `CodeChunker`; never raises for any language or text), `DEFINITION_KINDS` (node type → `function` / `method` / `class` per language), `GRAMMAR_LANGUAGES`, `WRAPPER_TYPES`, `load_cached_grammar()` (cached per language, `None` + one WARNING on `CacheMissError`), `download_grammars()`, `find_definitions()`, `find_row_range()` (wrappers and comments above), `group_lines_by_owner()`, `DEFAULT_MAX_CHUNK_CHARACTERS` = 4000, `max_search_text_bytes` passed on to `split_long_chunks()`; called for a PR over the size cap (Flow D), through `CodeSearchTools.chunk_file` from `entrypoints/api/dependencies.py` |
| `src/prdrift/adapters/retrieval/cloudflare_embedder.py` | `CloudflareEmbedder` (`Embedder`, ADR-0023): an embedding model on Cloudflare Workers AI, picked by `CloudflareModel` (`BGE_M3_ON_CLOUDFLARE`, default; `QWEN3_ON_CLOUDFLARE`, ADR-0025) and a `TextRole`; `make_request_body()`: bge-m3 one `text` field with `truncate_inputs` false, Qwen3 `queries` with `QWEN3_QUERY_INSTRUCTION` or `documents`; `CLOUDFLARE_MODEL_NAME` / `QWEN3_CLOUDFLARE_MODEL_NAME` / `CLOUDFLARE_MODEL_REVISION`, `MAX_TEXTS_PER_REQUEST` = 100 (bge-m3), `QWEN3_MAX_TEXTS_PER_REQUEST` = 32, `MAX_CHARACTERS_PER_REQUEST` = 50,000, `split_into_batches()`, `make_sendable()`, `embed_batch()` (one request), `raise_for_error_status()` (`DAILY_ALLOWANCE_ERROR_CODES` = 3036, 4006), `embed_and_count()` (input tokens from `result.meta`, else one per UTF-8 byte with `ESTIMATED_TOKENS_NOTE`), `refuse_texts_too_long()` (Qwen3: over `QWEN3_MAX_TEXT_BYTES` = 8,192 bytes, nothing is sent; `max_text_bytes` tells the chunker), `close()` and a with-block; with Qwen3, the code search embedder of the free mode for a PR over the size cap (Flow D, made by `make_search_embedders()`); bge-m3 is used by the experiments only |
| `src/prdrift/adapters/retrieval/voyage_embedder.py` | `VoyageEmbedder` (`Embedder`, ADR-0025 paid mode, moved from the experiments): `input_type` query / document by `TextRole`, `truncation` false, at most `VOYAGE_BATCH_SIZE` = 32 texts and the tier's estimated tokens a request (`split_by_estimated_tokens()`, `estimate_tokens()`), distinct non-blank texts once, unit vectors of `VOYAGE_VECTOR_SIZE` = 1024, `embed_and_count()` (tokens from `usage.total_tokens`, else one per UTF-8 byte with `ESTIMATED_TOKENS_NOTE`); `post_to_voyage()` (waits its turn on a `RequestPacer`, waits out HTTP 429 up to `VOYAGE_RETRY_LIMIT` = 5 tries, each wait `read_retry_after()` capped at `MAX_RETRY_WAIT_SECONDS` = 60) and `raise_for_error_status()` give one-line `EmbeddingServiceError`s (401 / 403 key, 429, 5xx, other 4xx, timeout, network), never the key; `VoyageLimits` (`VOYAGE_FREE_TIER`, `VOYAGE_TIER_1`, the product's), `get_shared_pacer()`; also imported by `experiments/retrieval_models.py` and `code_retrieval.py`; the code search embedder of the paid mode for a PR over the size cap (Flow D, made by `make_search_embedders()`) |
| `src/prdrift/adapters/retrieval/factory.py` | `make_search_embedders()` (`SearchEmbedders` of the code search mode: Qwen3 on Cloudflare or voyage-4 with one shared pacer), `check_code_search_settings()` (mode and, for `paid`, the Voyage key and a known price of voyage-4; run at server start; the free mode's Cloudflare keys are checked when its embedders are made), `read_cloudflare_keys()`; called by the API dependencies and `scripts/select_pull_request_code.py` |
| `src/prdrift/application/link_pull_request.py` | `find_task_key()`: the Jira key a branch name starts with, only of the `jira:` project (R-17); `find_linked_documents()`: the PRDs a PR belongs to, by changed files and `.prdrift.yml` globs |
| `src/prdrift/application/triggers.py` | `Trigger` (`Enum`: pull request, `/drift check`, a decision command), `decide_trigger()`: whether an event starts a check; `read_decision_command()` gives decision, document name, ids and reason, and reads no line over `MAX_COMMAND_LINE_CHARACTERS`; `split_decision_arguments()` goes through the words once; one switch (`triggers.comment_command`) and one trust rule for both comment commands; every skip logged at INFO |
| `src/prdrift/domain/checklist.py` | `build_checklist()` (approved requirements + `JudgedStatus` items → `Checklist`, sorted by requirement number), `choose_shown_statuses()` (the newest run of each PR first, by `rank_run()`; then over all PRs `rank_judged_status()`: `DECISIVE_STATUSES` first, then newest finish time, higher run id on a tie; ids outside the approved version dropped), `shorten_quote()` (`MAX_QUOTE_CHARACTERS` = 120), `NOT_CHECKED`, `ChecklistStatus`, `Checklist.count_by_status()` in `STATUS_ORDER` (a test keeps it equal to `Status` + `NOT_CHECKED`); called by `application/living_checklist.py` |
| `src/prdrift/domain/checklist_markdown.py` | `render_checklist_markdown()` (CLI), `render_checklist_details()` and `render_checklist_cut_note()` (PR comment), `render_checklist_body()`: header with document, version and counts, one table (REQ-ID, requirement, quote, flags, status, evidence, source = PR, "(not merged)" for an open or abandoned PR, and UTC time); free text through `make_table_cell()`; called by `prdrift checklist` |
| `src/prdrift/application/living_checklist.py` | `load_checklist()`: the version (newest, or `--version N`), its approved list (`list_approved_requirements()` = `RequirementReview.checked`, `None` when no decision on it counts), the latest statuses from `RunHistory`, then `build_checklist()`; `ChecklistError` for an unknown document or version and a numbered version without approved requirements; `build_run_checklist()` for the PR comment (stored statuses + this run's from memory) |
| `src/prdrift/domain/pull_request_comment.py` | `render_document_section()` lists `NOT_VERIFIED` items under "Not verified: files PRDrift did not read" (`NOT_VERIFIED_SECTION_NOTE`) after the `MISSING` list, never in the table: `render_not_verified_items()` shows the unread files once above the list when every requirement names the same ones, else under each requirement, with the model's reason; `render_secret_filter_notes()` above the sections (`MASKED_SECRETS_NOTE` with the count only, `SECRET_STORES_NOTE` with the skipped paths made safe); footer with the LLM cost and, when the run embedded texts, `embedding_cost` apart; `PULL_REQUEST_COMMENT_MARKER`, `ChecklistSection` and the checklist markers (sections after the document sections, left out of `make_result_fingerprint()`, replaced by their cut notes first when the comment is too long, `is_within_comment_limit()`), `render_pull_request_comment()` (decision message, how many requirements in force were checked, folded "Waiting for the PM": new, reworded with "Why ambiguous" when the new reading is ambiguous (`render_ambiguity_reason()`), lost), `render_ungrounded_requirements()` ("Quote not in the PRD", with the reject command only when decisions are kept; `NO_QUOTE_FOUND_NOTE` when none is left to check), `render_section_heading()` (a PRD path, or "Jira card: {KEY}, version N" + `TASK_SOURCE_NOTE`), `render_decision_comment()`, `render_problem_comment()` (with the decision message too), `make_result_fingerprint()` (sha256 without run id and cost via `remove_run_details()`, ADR-0020), `cut_to_comment_limit()` (cut point counted without run id and cost) and the escaping helpers; `RetrievedCodeSummary` + `render_retrieved_code_note()` (`RETRIEVED_CODE_NOTE` under the heading, the search model in backticks so `@cf` mentions nobody) + `describe_check_calls()` (in the footer after the cost, so out of the fingerprint); `UNDOCUMENTED_NOT_JUDGED_NOTE` for a section with `is_checked_on_retrieved_code`; `embedding_costs` (one per model); `RUN_DETAILS_RESERVE` 400 |
| `tests/unit/test_github_client.py` | `GitHubClient` through `httpx.MockTransport` with GitHub-shaped JSON from `tests/fixtures/github/`: diff + files, `per_page=100` and pagination stops (short page, empty page, 3000), 406, 401/404 without the token, rate limit (reset time, retry-after first, bare 429, message), 403 permissions, 5xx, timeout, network error, publish: stored id with the same fingerprint (one PATCH, no list, also with 3001 comments), changed fingerprint (minimize + POST), failed minimize (GraphQL errors, 403 → PATCH + WARNING), stored id gone (404 → search; with a changed result no minimize WARNING), newest own comment, 3000/3001 comments without a stored id publish nothing and 2999 get a new comment, another user's marker; `get_file_text()`: path and ref, byte order mark, 404 → None, 1 MB limit, not UTF-8, a path we do not read; `list_pull_request_files()`: patch and changed lines, three pages, a list cut at 3000 with the PR's count of 3000 and 3500, a large file without patch (not binary), an empty added file (not binary), a copied file without `previous_path`, the cut-list WARNING only above 3000, a rename or mode change without changes, status mapping, Unicode and spaces in paths, a file without a name, a strange file count |
| `tests/unit/test_pull_request_diff.py` | `read_pull_request_diff()` with `FakeGitHubClient`: the assembled diff of a small PR equals the filtered whole diff (index lines, a path with a space, a quoted non-ASCII path, a binary file, a lock file, a 100 % rename; the file list built with `convert_listed_file()`), noise dropped and every path kept for linking, `ignored_paths` skip the whole diff, unlisted files counted, other code host errors not swallowed; `assemble_unified_diff()` read back by `parse_unified_diff()` for every change kind, Unicode, quotes, escapes and no newline at the end; `quote_git_path()` round trip; Windows line ends give the same file on both ways (`remove_windows_line_ends()`); each dropped file logged at DEBUG with its reason; `describe_nothing_to_check()` |
| `tests/unit/test_noise_filter.py` | `filter_changed_files()`: `ignored_paths` with reasons, `*` inside one folder, `**` drops everything, the team's rule named first, built-in noise by name (lock, generated, binary, serialized asset; `.asset`, `.json` kept), binary flag, no patch, rename and mode change without hunks dropped (also from a parsed diff), a file with changed lines but no patch text kept, an emptied, an added empty and a deleted file kept, Unicode and spaces, files beyond the list counted (3000 and 3500) |
| `src/prdrift/application/accounting.py` | `ask_with_accounting()` (`ledger=` and `run_entries=` required: forgetting one is a `TypeError`), `AccountedEmbedder` (the embedder of one run; `write_ledger_entry()` = one `embedding` entry per run, ADR-0023 point 8), `choose_entries_of_kind()`, `summarize_embedding_costs()` (one `EmbeddingCost` per provider and model, first used first), `CallKind`, `LedgerEntry` (`call_kind`, `text_count`, `token_count_note`; old lines read as `llm`), `Ledger` protocol (`append_entry`, `sum_by_model`), `JsonLinesLedger` (`data/ledger.jsonl`), `new_run_id()`, `iterate_ledger_entries()` (a generator), `read_ledger()`, `sum_ledger_entries()` → `LedgerTotals` (also of one run's `run_entries`, for the footer, CLI and API), `sum_entries_by_model()` (per call kind, provider and model) |
| `src/prdrift/domain/cost.py` | Prices per million tokens (Anthropic; Ollama cloud models `gemma4:cloud`, `gpt-oss:20b-cloud`; Voyage `voyage-4`, the only place of its price), `FREE_PROVIDERS` (groq, cloudflare), `is_free_call()` (a free provider or a local Ollama model; an Ollama cloud model is paid), `compute_cost_usd()`, `check_price_is_known()` and `check_embedding_price_is_known()` (before the first paid call), `compute_embedding_cost_usd()` (0.0 for the `local` embedder), `EmbeddingCost` + `format_embedding_cost()`, `format_cost()` ("cost $…", "cost n/a (free provider)" or "cost unknown", decided by provider and model; the CLI and the PR comment footer both use it) |
| `src/prdrift/domain/models.py` | All data shapes; the model's schema is `ExtractedRequirement`, so `req_id`, `quote_key` and `anchor_id` (filled by our code) are hidden from it; `raise_phase_to_first()` turns a phase below 1 into 1; `REQ_ID_PATTERN` = `REQ-` + three or more ASCII digits, the same as the database CHECK |
| `src/prdrift/domain/requirements.py` | `normalise_quote()` (whitespace, case, typography, paired Markdown marks; shared by the quote key and grounding), `collapse_whitespace()`, `make_quote_key()`, `assign_requirement_ids()`, `validate_stored_requirement()`, `carry_over_requirement_ids()` (same quote and text first, then same quote; each id once), `make_content_hash()` (what a decision follows) |
| `src/prdrift/domain/file_kinds.py` | `find_holdable_categories(file_path)`: which requirement categories a file can implement, by its path alone; the table `FILE_KINDS` (`FileKind`: name patterns, categories, optional folders; first match wins), lock and generated files through `domain/diff.py` `find_noise_reason()`, any other file every category; used only by `unread_files.py` `select_unread_files()`, never by the noise filter (ADR-0015) |
| `tests/unit/test_file_kinds.py` | files that hold nothing, only `other`, some categories or all; product code whose name looks like a test or a document stays code; patterns are lower case and not repeated |
| `src/prdrift/domain/unread_files.py` | `find_unread_files(filtered_files)` → `UnreadFiles` (dropped files with a reason in `EVIDENCE_DROP_REASONS`, unlisted count), `describe_unread_files()` (`domain/diff.py` `name_dropped_files()`: up to `MAX_NAMED_DROPPED_FILES` = 10 named with their reasons, the rest counted; `describe_unlisted_files()`), `split_not_verified_reason()` (model reason, unread files or `None`), `select_unread_files(unread_files, category)` (keeps the files whose `find_holdable_categories()` has the category; `None` keeps all), `mark_not_verified(check_result, unread_files, requirements)` (`MISSING` → `NOT_VERIFIED` when that requirement's unread files are not empty, reason + `NOT_VERIFIED_REASON_SEPARATOR` + those files; idempotent); called by `ingest_webhook.py` `check_document()` and `evals/run_evals.py` (ADR-0015) |
| `tests/unit/test_unread_files.py` | which drop reasons count, `MISSING` → `NOT_VERIFIED` with the files named, `DONE` / `CONTRADICTED` / `NEEDS_DECISION` kept, nothing unread or only a lock file keeps `MISSING`, an image keeps a `functional` / `limit` / `security` requirement `MISSING` and may hold a `ui` / `other` one, an ignored path does not hide the file type, a compiled program holds no `ui` requirement, a prefab counts for every category, each requirement names only its own files, unlisted files count for a limit, an unknown requirement counts every file, idempotent, unlisted files, 10 named and the rest counted, Unicode paths |
| `src/prdrift/domain/status_rules.py` | `replace_model_not_verified()`: a model answer `NOT_VERIFIED` becomes `MISSING` (`MODEL_NOT_VERIFIED_REASON_PREFIX`), run in `apply_status_gate()`; both rules share `replace_status_with_missing()`. `replace_model_not_in_this_pr()`: a model answer `NOT_IN_THIS_PR` becomes `MISSING` with the reason prefix `MODEL_NOT_IN_THIS_PR_REASON_PREFIX` (starts with `gate: `), `diff_quote` dropped; idempotent; called by `apply_status_gate()` and on a check-cache hit in `ingest_webhook.py` (ADR-0024: only a person sets `NOT_IN_THIS_PR`) |
| `src/prdrift/domain/requirement_review.py` | `review_requirements()`: the newest requirements as accepted, new, new readings, lost and ungrounded (quote not in the PRD; only a reject counts for it), from the decisions; a decision stays in force while its quote is in the PRD (ADR-0018), matched by id and content (`make_decision_key()`), then by id and quote (`find_decisions_in_force()`); `find_latest_decisions()` |
| `tests/unit/test_*.py` | One test file per module above; no test calls a real model |
| `tests/conftest.py` | two autouse fixtures: `config.DATA_DIR` (the CLI's data and ledger paths) points into each test's `tmp_path`; the API settings cache and `app.dependency_overrides` are cleared around every test |
| `tests/unit/test_architecture_rules.py` | rule 5: only `accounting.py` calls `ask_for_json`; rule 4: no `yaml.load` and its unsafe relatives in `src/`; API endpoint modules do not import `config` (all checked with `ast`) |
| `tests/integration/test_postgres_records.py` | the three tables at work: a repeated delivery is a duplicate after a new engine (a restart), the delivery states (fresh and stale `received`, `done`, `failed`, a stale row claimed by exactly one of two threads), 30-day clean-up, cache round trip, other tenant, upsert, `last_used_at`, damaged entry, a cache hit on the webhook path makes 0 LLM calls and 0 rows, a failed row write is logged and the run goes on, `import-ledger` totals equal the file's, a second import adds nothing, batches, refused run ids; our PR comments: round trip with the repository row created, upsert, rename, other tenant, CHECK on the fingerprint |
| `tests/integration/test_postgres_run_history.py` | the run history on the webhook path with every store in the database: a published run keeps its statuses with the diff quote and the cost of its `llm_calls` rows, a cache hit has `from_cache` and no LLM call, a failed run has its `error_type` and no document checks, a skipped run whose code search failed keeps its cost and has no `error_type`, no history row holds the diff, a merged PR gets one row also when sent twice, a PRD named twice in the config gives one document check, a status of a requirement outside the checked set is left out and logged |
| `tests/integration/test_postgres_checklist.py` | the reads behind `prdrift checklist`: the newest run of each PR, then the latest decisive and other statuses across PRs, the query against the domain rule on random histories, a later `CONTRADICTED`, the higher run id on the same finish time, a run that was not published, merged and not merged PRs (the same PR number in another repository does not count), versions up to N, another document, one SELECT for many requirements and runs (counted with a cursor event), decisions up to a version, `load_checklist()` end to end |
| `tests/integration/test_postgres_tenant_isolation.py` | NFR-8 until Row-Level Security (M7): tenant `other` stores the same document name, file and diff through every Postgres store; every public method called for `local` returns none of its rows (snapshot store, decisions, ledger totals and import, check cache with the same key, PR comments, run history, merges, the latest statuses of the same document, a document version), the same PR number takes two advisory locks, delivery ids stay global on purpose (§2.11), and a row of `other` pointing to a parent of `local` is refused by its composite key (decisions, runs, document checks, statuses, comments, merges, deliveries) |
| `tests/integration/test_postgres_pull_request_lock.py` | the advisory lock in a real database: a second run of one PR waits, the holder is `idle` (no open transaction), released after an error, a wait over the limit fails and leaves `lock_timeout` at 0 on the pooled connection, two parallel webhook runs make 2 LLM calls (extraction + check) and one comment, a dropped holder connection ends the run without an error, a waiting run logs it |
| `tests/unit/test_pull_request_lock.py` | the in-process lock: wait (and its log line), no log without a wait, another PR does not wait, release after an error, wait over the limit, a stable signed 64-bit advisory lock id per tenant, repository and PR |
| `tests/unit/test_cli.py` | `prdrift ingest` (also `--jira` against a fake Jira: only the "Done when" section, the AI-extracted line, no section → exit 1 with no LLM call, 401 / 404 / timeout as one line without the token, usage errors) / `approve` / `checklist` (stdout, `--out` as UTF-8, `--version`, unknown name or version and never approved → exit 1, files or a bad version → exit 2, Hebrew on a cp1252 console) / `check` / `ledger` / `import-ledger` / `config` through `cli.main()` with a fake client and a temporary `DATA_DIR`; exit codes 0, 1, 2 |
| `tests/unit/test_task_text.py`, `test_task_documents.py`, `test_jira_client.py` | ADF marks, nested and numbered lists, code blocks, unknown and broken nodes, Hebrew and Cyrillic text, empty description; the section cut (last section, two sections, code block, any case); the Jira adapter through `httpx.MockTransport` (path, fields, Basic auth, every error status, timeout, network error, not JSON, no fields, a bad key sends nothing, the token in no message or log) |
| `tests/unit/test_api.py` | `/health` and `/v1/checks` through FastAPI's `TestClient` with a fake client: 200, 422 (incl. size limits, duplicate `req_id`), 503, 504, 502 and 500 without the error text; a sent `quote_key` is replaced by the server's; startup fails on a bad provider or timeout |
| `tests/unit/test_pull_request_jira_card.py` | Flow D with a fake `TaskReader`: a branch key checks the card only (the `prd:` entry not read, only "Done when" in the extraction prompt), `jira:{KEY}` with its version, `/drift approve` of the branch's card stored and checked, another card refused, approve before the first read, no `jira:` → no Jira call, branches without a key of the project, a config with only `jira:`, card not found / no "Done when" / no Jira login → problem comment with no LLM call, an unchanged card not extracted again; `tests/integration/test_webhook_decisions_postgres.py` adds a card changed between two pushes (version 2, approvals kept by quote) |
| `tests/unit/test_process_pull_request_event.py` | Flow D with fakes: full path, cache hit and miss, no link, draft, errors publish nothing, broken config, missing PRD, large diff (`406` assembled from the file list and checked, also for a comment command; `ignored_paths` read the file list; a lock file never in the prompt; an ignored file gives `NOT_VERIFIED`, also from the cache, a dropped lock file or an added image keeps a limit `MISSING`; only noise files: problem comment, no LLM call), two parallel deliveries of one head (one paid check, one comment), a push during the check or an old-head problem comment publishes nothing, a failed run frees the lock, a wait over the lock limit publishes nothing, the stored comment goes to the next run, a new head stores the new comment, a failed comment save is a warning; run records: published (commits, cost, trigger, delivery id, diff hash not the diff), failed with its error type, problem comment, skipped, comment command, none for an event that asks for no check, a lost record is a warning |
| `tests/fakes.py` | `FakeLLMClient`: a fixed JSON answer or a given error, set tokens, counts calls, keeps prompts; `FakeGitHubClient`: DiffSource, Publisher and file reader in one object, files keyed by path and commit; refs from its `code_change`, the file list given or parsed from that diff (requests counted); `make_requirement()`: a `Requirement` with its `quote_key` made from the quote |

</details>
