# PRDrift — current flow (as built)

What the code does today, file by file. `ARCHITECTURE.md` is the target; this file is the present.
Update it in the same change whenever a file in `src/`, `prompts/`, `experiments/` or `scripts/` is
added, removed, renamed or rewired.

**State:** week 4, day 2 done (commit `033d28e`, 2026-10-08). Entry points are still the
`python -m ...` mains; `entrypoints/cli.py` arrives on day 6.

## Flow A — ingest a document (`ingest_document.py`)

Document → snapshot → requirements, each step done once per version (0 LLM calls on a repeat).

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    user(["uv run python -m prdrift.application.ingest_document {file}"])
    user --> ingest["application/ingest_document.py<br/>ingest_document()"]

    ingest -->|"bad suffix"| err(["ValueError: allowed .docx, .md"])
    ingest -->|"sha256 of file bytes"| hash["domain/snapshot.py<br/>compute_sha256()"]
    hash --> findsnap["Stored snapshot?<br/>blob_local.py<br/>find_snapshot_by_source_hash()"]

    findsnap -->|"yes: reuse"| req
    findsnap -->|"no: .docx"| docx["adapters/documents/docx_reader.py<br/>read_docx_snapshot()"]
    findsnap -->|"no: .md"| md["adapters/documents/markdown_reader.py<br/>read_markdown_snapshot()"]
    docx --> savesnap["blob_local.py<br/>save_snapshot()"]
    md --> savesnap
    savesnap --> data1(["data/snapshots/{content_hash}/<br/>snapshot.json + snapshot.md"])
    savesnap --> req

    req["Stored requirements?<br/>blob_local.py load_requirements()<br/>key: content_hash + prompt + model"]
    req -->|"yes: 0 LLM calls"| post
    req -->|"no"| extract["application/extract_requirements.py<br/>extract_requirements()"]
    extract --> prompt1["application/prompt_loader.py<br/>prompts/extract_requirements/v1.md"]
    extract --> llm["adapters/llm/ollama_client.py<br/>ask_model_for_json()"]
    llm --> ollama(["Ollama: config.LLM_MODEL"])
    extract -->|"validate JSON"| models["domain/models.py<br/>ExtractionResult, Requirement"]
    extract --> post

    post["Anchors and grounding, every run"]
    post --> anchor["domain/snapshot.py<br/>find_anchor_for_quote()"]
    post --> ground["domain/grounding.py<br/>find_ungrounded_ids()"]
    post -->|"after a new extraction"| savereq["blob_local.py<br/>save_requirements()"]
    savereq --> data2(["data/snapshots/{content_hash}/requirements/<br/>{prompt}__{model}.json"])
    post --> out(["IngestResult: one line per requirement + reuse summary"])
```

## Flow B — check a PR diff (`check_pr.py`)

Not wired to Flow A yet: it re-extracts requirements from the raw file on every run (no snapshot,
cache, anchors or grounding). Day 6 replaces this `main()` with `prdrift check`, which reads stored
requirements.

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart TD
    user(["uv run python -m prdrift.application.check_pr {prd.md} {change.diff}"])
    user --> extract["application/extract_requirements.py<br/>extract_requirements()"]
    extract --> llm2
    extract --> check["application/check_pr.py<br/>check_pr()"]
    check --> prompt2["application/prompt_loader.py<br/>prompts/check_pr/v1.md"]
    check --> llm2["adapters/llm/ollama_client.py<br/>ask_model_for_json()"]
    llm2 --> ollama(["Ollama: config.LLM_MODEL"])
    check -->|"validate JSON"| models["domain/models.py<br/>CheckResult, RequirementStatus"]
    check --> out(["one line per status + undocumented behaviour"])
```

## Experiments and tools (outside `src/`, nothing in `src/` imports them)

```mermaid
%%{init: {'theme': 'dark'}}%%
flowchart LR
    v0["experiments/drift_v0.py<br/>week-2 spike, text parsing"] --> ollama(["Ollama"])
    v1["experiments/drift_v1.py<br/>12 checks on case1–3"] --> extract["extract_requirements()"]
    v1 --> check["check_pr()"]
    v1 -.->|"truth copied from"| cases1["cases/criteria.md, case1–3.diff,<br/>expected.md"]
    ev["experiments/eval_extraction.py<br/>recall / precision"] --> extract
    ev --> ground["find_ungrounded_ids()"]
    ev -.->|"truth copied from"| cases2["cases/prd_discount.md,<br/>prd_discount_expected.md"]
    sync["scripts/check_docs_sync.py"] -.->|"compares"| docs["docs/PRD.md ↔ docs/PRD.ru.md"]
```

## Shared by every flow

| File | Role |
|---|---|
| `src/prdrift/config.py` | `LLM_MODEL`, run mode (`PRDRIFT_ENV`), `configure_logging()` |
| `src/prdrift/domain/models.py` | All data shapes; `anchor_id` hidden from the model's schema |
| `tests/unit/test_*.py` | One test file per module above; no test calls a real model |
