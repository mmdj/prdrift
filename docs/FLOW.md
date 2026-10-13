# PRDrift — current flow (as built)

What the code does today, file by file. `ARCHITECTURE.md` is the target; this file is the present.
Update it in the same change whenever a file in `src/`, `prompts/`, `experiments/` or `scripts/` is
added, removed, renamed or rewired.

Diagram rules (some Markdown viewers render all diagrams of a file on one page and silently drop
one when they clash or grow too complex): node ids carry a per-diagram prefix (`a_`, `b_`, `c_`,
`l_`, `x_`); only plain boxes `[...]` and rounded boxes `([...])`, no diamonds, subgraphs or cylinders.

**State:** week 4, day 4 in progress (2026-10-10): every LLM call goes through the `LLMClient` port;
three providers (`ollama`, `ollama-openai`, `groq`) chosen by `PRDRIFT_LLM_PROVIDER` (see "LLM
clients"). Entry points are still the `python -m ...` mains; `entrypoints/cli.py` arrives on day 6.

## Flow A — ingest a document (`ingest_document.py`)

Document → snapshot → requirements, each step done once per version (0 LLM calls on a repeat).

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    a_user(["uv run python -m prdrift.application.ingest_document {file}"])
    a_user --> a_ingest["application/ingest_document.py<br/>ingest_document()"]

    a_ingest -->|"bad suffix"| a_err(["ValueError: allowed .docx, .md"])
    a_ingest -->|"sha256 of file bytes"| a_hash["domain/snapshot.py<br/>compute_sha256()"]
    a_hash --> a_findsnap["Stored snapshot?<br/>local_files.py<br/>find_snapshot_by_source_hash()"]

    a_findsnap -->|"yes: reuse"| a_req
    a_findsnap -->|"no: .docx"| a_docx["adapters/documents/docx_reader.py<br/>read_docx_snapshot()"]
    a_findsnap -->|"no: .md"| a_md["adapters/documents/markdown_reader.py<br/>read_markdown_snapshot()"]
    a_docx --> a_savesnap["local_files.py<br/>save_snapshot()"]
    a_md --> a_savesnap
    a_savesnap --> a_data1(["data/snapshots/{content_hash}/<br/>snapshot.json + snapshot.md"])
    a_savesnap --> a_req

    a_req["Stored requirements?<br/>local_files.py load_requirements()<br/>key: content_hash + prompt + provider + model"]
    a_req -->|"yes: 0 LLM calls"| a_post
    a_req -->|"no"| a_extract["application/extract_requirements.py<br/>extract_requirements()"]
    a_extract --> a_prompt1["application/prompt_loader.py<br/>prompts/extract_requirements/v1.md"]
    a_extract --> a_llm(["LLMClient.ask_for_json()<br/>see LLM clients"])
    a_extract -->|"validate JSON"| a_models["domain/models.py<br/>ExtractionResult, Requirement"]
    a_extract --> a_post

    a_post["Anchors and grounding, every run"]
    a_post --> a_anchor["domain/snapshot.py<br/>find_anchor_for_quote()"]
    a_post --> a_ground["domain/grounding.py<br/>find_ungrounded_ids()"]
    a_post -->|"after a new extraction"| a_savereq["local_files.py<br/>save_requirements()"]
    a_savereq --> a_data2(["data/snapshots/{content_hash}/requirements/<br/>{prompt}__{provider}__{model}.json"])
    a_post --> a_out(["IngestResult: one line per requirement + reuse summary"])
```

## Flow B — check a PR diff (`check_pr.py`)

Not wired to Flow A yet: it re-extracts requirements from the raw file on every run (no snapshot,
cache, anchors or grounding). Day 6 replaces this `main()` with `prdrift check`, which reads stored
requirements.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    b_user(["uv run python -m prdrift.application.check_pr {prd.md} {change.diff}"])
    b_user --> b_extract["application/extract_requirements.py<br/>extract_requirements()"]
    b_extract --> b_llm2
    b_extract --> b_check["application/check_pr.py<br/>check_pr()"]
    b_check --> b_prompt2["application/prompt_loader.py<br/>prompts/check_pr/v1.md"]
    b_check --> b_llm2(["LLMClient.ask_for_json()<br/>see LLM clients"])
    b_check -->|"validate JSON"| b_models["domain/models.py<br/>CheckResult, RequirementStatus"]
    b_check --> b_out(["one line per status + undocumented behaviour"])
```

## Flow C — read a PR diff from git (`local_git.py`)

Built on day 3, not wired to Flow B yet: Flow B still reads a saved `.diff` file. Day 6 `prdrift check
--repo PATH --base REF --head REF` calls `get_code_change()` and passes its `diff` to `check_pr()`.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    c_user(["uv run python -m prdrift.adapters.vcs.local_git {repo} {base} {head}"])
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

## LLM clients (used by Flows A and B and the experiments)

`main()` builds one client with `make_llm_client(config.LLM_PROVIDER)` and passes it down;
`extract_requirements()` and `check_pr()` see only the `LLMClient` port, never a provider.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    l_env(["PRDRIFT_LLM_PROVIDER, default ollama<br/>config.py checks the name"])
    l_env --> l_factory["adapters/llm/factory.py<br/>make_llm_client(provider, model)"]
    l_factory -->|"unknown provider or no GROQ_API_KEY"| l_err(["ValueError before any call"])
    l_factory -->|"ollama"| l_native["adapters/llm/ollama_client.py<br/>OllamaClient: format=schema, num_ctx"]
    l_factory -->|"ollama-openai, groq"| l_compat["adapters/llm/openai_compat.py<br/>OpenAICompatibleClient: response_format"]
    l_native --> l_ollama(["Ollama: localhost:11434"])
    l_compat --> l_ollama2(["Ollama /v1 or api.groq.com"])
    l_native --> l_fence["adapters/llm/json_text.py<br/>strip_code_fence()"]
    l_compat --> l_fence
    l_native -->|"stop reason length or window 95% full"| l_cut(["LLMResponseError: answer cut off<br/>or prompt may be trimmed"])
    l_compat -->|"finish reason length"| l_cut
    l_native -->|"SDK error, server down"| l_provider(["LLMProviderError: status_code,<br/>is_temporary for 429 and 5xx"])
    l_compat -->|"SDK error after its 2 retries"| l_provider
    l_fence --> l_answer(["application/ports.py LLMAnswer:<br/>text, tokens, duration_ms, stop_reason"])
```

## Experiments and tools (outside `src/`, nothing in `src/` imports them)

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart LR
    x_v0["experiments/drift_v0.py<br/>week-2 spike, text parsing"] --> x_ollama(["Ollama"])
    x_v1["experiments/drift_v1.py<br/>12 checks on case1–3, --provider --model"] --> x_extract["extract_requirements()"]
    x_v1 --> x_check["check_pr()"]
    x_v1 -.->|"truth copied from"| x_cases1["cases/criteria.md, case1–3.diff,<br/>expected.md"]
    x_ev["experiments/eval_extraction.py<br/>--provider --model --prompt-version --repeats"] --> x_extract
    x_ev --> x_results(["experiments/results/eval_*.json, git-ignored"])
    x_ev --> x_ground["find_ungrounded_ids()"]
    x_ev -.->|"truth copied from"| x_cases2["cases/prd_discount.md,<br/>prd_discount_expected.md"]
    x_sync["scripts/check_docs_sync.py"] -.->|"compares"| x_docs["docs/PRD.md ↔ docs/PRD.ru.md"]
```

## Shared by every flow

| File | Role |
|---|---|
| `src/prdrift/config.py` | LLM provider (`PRDRIFT_LLM_PROVIDER`), run mode (`PRDRIFT_ENV`), `configure_logging()` |
| `src/prdrift/application/ports.py` | `LLMClient` protocol, `LLMAnswer`, `LLMResponseError`, `LLMProviderError` |
| `src/prdrift/domain/models.py` | All data shapes; `anchor_id` hidden from the model's schema |
| `tests/unit/test_*.py` | One test file per module above; no test calls a real model |
| `tests/fakes.py` | `FakeLLMClient`: a fixed JSON answer, counts calls, keeps prompts |
