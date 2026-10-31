# PRDrift

[![CI](https://github.com/mmdj/drift-detector/actions/workflows/ci.yml/badge.svg)](https://github.com/mmdj/drift-detector/actions/workflows/ci.yml)

PRDrift checks a pull request against the requirements of its PRD. It reads the PRD (`.docx` or
Markdown), extracts the requirements with an LLM, and tells you for each requirement whether the
code change does it, misses it or breaks it. It also lists behaviour that the PRD does not describe.

Status: `v0.1.0` (milestone M1), a command-line prototype with a first HTTP API. Product requirements:
[`docs/PRD.md`](docs/PRD.md); architecture: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Quick start

You need Python 3.14, [uv](https://docs.astral.sh/uv/) and git. The default LLM provider is
[Ollama](https://ollama.com/) (`gemma4:cloud`), which is free and needs no API key. Install Ollama,
start it and sign in (`ollama signin`): `gemma4:cloud` runs in Ollama's cloud through your local
Ollama.

1. Install the dependencies:

   ```bash
   uv sync
   ```

2. Create your `.env` from the example and fill in only what you need. Groq and Anthropic need an
   API key; Ollama does not. The file is git-ignored, so your keys stay on your machine.

   ```bash
   cp .env.example .env
   ```

3. Run one of the three commands. Add `--env-file .env` so `uv` loads your settings, and
   `--provider` to pick a provider for one run (`ollama`, `ollama-openai`, `groq`, `anthropic`).

   **`ingest`** reads a PRD and extracts its requirements. The result is saved under `data/`, so the
   next run with the same file, prompt, provider and model reuses it and makes no LLM call:

   ```bash
   uv run --env-file .env prdrift ingest cases/prd_discount.docx
   ```

   ```text
   ...
   REQ-007 | functional | - | p-0018 | Discounts apply only to customers in Israel and Cyprus.
   snapshot: reused | requirements: new | ungrounded: none
   ```

   **`check`** checks a code change against the PRD's requirements. The change comes from a saved
   diff (`--diff`) or from a local git repository (`--repo` with `--base` and `--head`):

   ```bash
   uv run --env-file .env prdrift check cases/criteria.md --diff cases/case2.diff
   ```

   ```text
   requirements: reused
   REQ-001 | DONE | Orders 100 or more are multiplied by 0.9, applying a 10% discount. | ...
   REQ-002 | MISSING | The code applies a percentage but does not cap the discount amount at 50. | ...
   REQ-003 | DONE | Orders under 100 return the total without modification. | return total
   Undocumented behaviour:
     none
   run 8691210b...: 868 in / 235 out tokens, 1.0 s, cost n/a (free provider)
   ```

   **`ledger`** sums every LLM call saved in `data/ledger.jsonl`, per provider and model:

   ```bash
   uv run --env-file .env prdrift ledger
   ```

   ```text
   anthropic | claude-opus-5-5 | 42 calls, 0 failed | 78019 in / 12514 out tokens | cost $0.5624 | median 3.3 s
   ```

## Repository config

A repository can keep its PRDrift settings in `.prdrift.yml` in its root folder: which source PRD
covers which code, ignored paths, critical categories, the budget per PR check and the triggers
(PRD F-13). Every field is optional; [`cases/prdrift.yml`](cases/prdrift.yml) is a commented
example. Check a file and see the settings with the defaults filled in:

```bash
uv run prdrift config --file cases/prdrift.yml
```

The file is untrusted input from the client's repository: it is read with `yaml.safe_load`;
aliases, duplicate keys and deep nesting are refused; unknown fields fail (a typo like
`ignore_paths` is reported, not ignored); paths must stay inside the repository; secrets never go
there (they stay in `.env`). A broken file gives one line per problem and exit code 1.

## Run the API

The same check is available over HTTP. Start the server:

```bash
uv run --env-file .env uvicorn prdrift.entrypoints.api.app:app
```

The API has no authentication yet (planned for milestone M6), so anyone who reaches the port spends
your LLM money: keep it on 127.0.0.1 (uvicorn's default) and never start it with `--host 0.0.0.0`.
A bad `PRDRIFT_LLM_PROVIDER` or `PRDRIFT_LLM_TIMEOUT_SECONDS` stops the server at startup.

Then open <http://127.0.0.1:8000/docs> for the interactive documentation. `GET /health` returns the
version; `POST /v1/checks` takes the requirements (as `prdrift ingest` stores them; the server
computes `quote_key` itself) and the diff as text, never as file paths, and returns the statuses,
the run id, tokens and cost. Everything in a request goes into a paid prompt, so its size is
limited: at most 300 requirements and 100 000 characters of requirement text in all, and a diff of
at most 200 000 characters. Errors: 422 for a bad request (empty or too large requirements, a repeated
`req_id`, a diff over the limit, an unknown provider), 502 when the provider fails or its answer is
unusable, 503 when the server has no API key for the requested provider, 504 when the provider does
not answer in time, 500 for anything else (details only in the server log).

## Development

Run the tests with `uv run pytest`, the linter with `uv run ruff check .` and the formatter check with
`uv run ruff format --check .`.

CI runs lint, format, tests (no live LLM calls) and the docs sync check on every push
([`.github/workflows/ci.yml`](.github/workflows/ci.yml)).

## Security

PR diffs and PRDs are untrusted data: prompts are filled in one pass with neutralised closing tags,
the model has no write tools, and a code comment that addresses the AI reviewer is reported, not
followed (injection regression case `cases/case6.diff`, PRD F-17).

## Cost baseline (v0.1.0)

Measured on 2026-10-19 with `experiments/baseline.py`. Every provider checked the same five code
changes (`cases/case1.diff` … `case5.diff`) against the same approved requirements
(`cases/criteria_requirements.json`), with prompt `check_pr/v1`. Each case has 4 checks (three
requirements and "undocumented behaviour"), so 20 checks per provider.

| Provider | Model | Score | Median tokens in / out | Median $ per PR | Median s | p95 s | Errors |
|---|---|---|---|---|---|---|---|
| ollama | gemma4:cloud | 17/20 | 883 / 236 | n/a | 0.9 | 1.5 | 0 |
| ollama-openai | gemma4:cloud | 17/20 | 883 / 236 | n/a | 1.4 | 3.0 | 0 |
| groq | openai/gpt-oss-20b | 16/20 | 1108 / 945 | n/a | 2.0 | 12.4 | 0 |
| anthropic | claude-opus-5-5 | 19/20 | 1880 / 214 | $0.0118 | 3.2 | 4.3 | 0 |

The sample is small: 20 checks per provider and one run, so one wrong answer moves the score by 5
points, and most of the difference comes from one case (case3). Read it as a first measurement, not
a final ranking; the larger evals come at milestone M3. "n/a" means a free provider. Extracting the
requirements is paid separately, about $0.024 on Opus 5.5, once per document version.
