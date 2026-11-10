# PRDrift

[![CI](https://github.com/mmdj/drift-detector/actions/workflows/ci.yml/badge.svg)](https://github.com/mmdj/drift-detector/actions/workflows/ci.yml)

PRDrift checks a pull request against the requirements of its PRD (product requirements document).
It reads the PRD (`.docx` or Markdown), extracts the requirements with an LLM, and tells you for each
requirement whether the code change does it, misses it or breaks it. It also lists behaviour that
the PRD does not describe.

Status: first release `v0.1.0` is tagged. Today PRDrift is a command-line tool and a local HTTP API;
a service that receives pull requests from GitHub is in progress. Product requirements: [`docs/PRD.md`](docs/PRD.md);
architecture: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md); the flow as built:
[`docs/FLOW.md`](docs/FLOW.md).

## Quick start (CLI)

You need Python 3.14, [uv](https://docs.astral.sh/uv/) and git. The default LLM provider is
[Ollama](https://ollama.com/) with `gemma4:cloud`: free, no API key; install Ollama, start it and
run `ollama signin`. Groq and Anthropic need a key in `.env` (git-ignored).

```bash
uv sync
cp .env.example .env
```

Four commands; add `--provider` (`ollama`, `ollama-openai`, `groq`, `anthropic`) to use another
LLM provider for one run. The examples use the demo shop in [`cases/`](cases/): a small discount PRD
and six code changes against it, the same data the cost baseline below is measured on.

- **`ingest`** reads a PRD and extracts its requirements. The result is stored under `data/`, so a
  repeat with the same file, prompt, provider and model makes no LLM call.
- **`check`** checks a code change against the PRD's requirements: a saved diff (`--diff`) or a
  local repository (`--repo` with `--base` and `--head`). It runs `ingest` first, so you can start
  with it.
- **`ledger`** sums every LLM call in `data/ledger.jsonl` per provider and model: tokens, $, time.
- **`config`** shows the repository settings (see "Repository config").

```bash
uv run --env-file .env prdrift check cases/criteria.md --diff cases/case2.diff
```

The first run extracts the requirements and says `requirements: new`; a repeat reuses them:

```text
requirements: reused
REQ-001 | DONE | Orders 100 or more are multiplied by 0.9, applying a 10% discount. | ...
REQ-002 | MISSING | The code applies a percentage but does not cap the discount amount at 50. | ...
REQ-003 | DONE | Orders under 100 return the total without modification. | return total
Undocumented behaviour:
  none
run 8691210b...: 868 in / 235 out tokens, 1.0 s, cost n/a (free provider)
```

Each line is `requirement | status | reason | line of the diff that proves it`. A status is `DONE`,
`MISSING`, `CONTRADICTED` (the code does the opposite), `NOT_IN_THIS_PR` or `NEEDS_DECISION` (a
person must decide). The last line is what this check cost.

## Run the API

```bash
uv run --env-file .env uvicorn prdrift.entrypoints.api.app:app
```

Open <http://127.0.0.1:8000/docs> for the interactive documentation. `GET /health` returns the
version; `POST /v1/checks` takes requirements (the JSON that `ingest` saves under `data/`) and a
diff, both **as text**, never as file paths, and returns the statuses, the run id, tokens and cost.
With a requirement from the demo PRD:

```bash
curl -s http://127.0.0.1:8000/v1/checks -H "Content-Type: application/json" -d '{
  "requirements": [{"req_id": "REQ-001", "category": "functional",
    "text": "Orders of 100 or more get a 10% discount.",
    "quote": "Orders with a total of 100 or more get a 10% discount."}],
  "diff": "+    if total >= 100:\n+        return total * 0.9\n"}'
```

There is no authentication yet (it is planned), so keep the server on 127.0.0.1 (uvicorn's default).
A bad provider, timeout or missing key in `.env` stops it at startup. Requests are size-limited
(300 requirements, 100 000 characters of requirement text, a 200 000-character diff), because all
of it goes into a paid prompt. Errors: 422 bad request, 502 provider failed or unusable answer, 503
no key for that provider on this server, 504 no answer in time, 500 anything else (details only in
the server log).

### GitHub webhook

`POST /v1/webhooks/github` receives signed `pull_request` and `issue_comment` deliveries. It answers
202 at once, and the check runs in the background: settings and PRDs are read from the base commit,
the diff is checked against every linked PRD, and the result is one PR comment, updated in place. A
new commit or a `/drift check` comment starts a check; a repeated delivery answers `duplicate` and an
identical check takes its result from the cache, with no LLM call. Set two values in `.env`:

| Variable | What it is |
|---|---|
| `PRDRIFT_GITHUB_WEBHOOK_SECRET` | The secret of the repository's webhook; without it the route answers 503 |
| `PRDRIFT_GITHUB_TOKEN` | A fine-grained token for that repository (see `.env.example`); without it a delivery that would start a check gets 503 |

A failed check publishes nothing and is written to the server log with its run id, repository and PR
number; a new push or `/drift check` starts it again. A broken `.prdrift.yml`, a linked PRD that
cannot be read and a diff that GitHub will not return or that has more than 200 000 characters give
a PR comment that names the problem, with no LLM call.

## Repository config

A repository keeps its settings in `.prdrift.yml`: which PRD covers which code, ignored paths,
critical categories, the budget per PR check and the triggers (PRD F-13). Every field is optional;
[`cases/prdrift.yml`](cases/prdrift.yml) is a commented example.

```bash
uv run prdrift config --file cases/prdrift.yml
```

The webhook reads the file from the base commit, so a pull request cannot change its own settings.
Anyone who can open a pull request in the checked repository can change the file, so it is read as
untrusted input: `yaml.safe_load` only; aliases, duplicate keys, deep nesting and unknown fields
fail; paths must stay inside the repository. A broken file gives one line per problem and exit
code 1.

## Security

- PRDs, comments and PR diffs are untrusted data, never instructions (PRD F-17).
- Prompts are filled in one pass, and a closing tag such as `</diff>` inside the data is neutralised.
- A status gate checks the model's proof: a `DONE` whose quote is not in the code becomes
  `NEEDS_DECISION`; the model has no write tools.
- Regression case [`cases/case6.diff`](cases/case6.diff) hides an injection in a code comment; it
  must be reported, not followed.
- No secrets in files: keys live in `.env` (git-ignored) and never in `.prdrift.yml`.

## How requirement IDs work

The model returns requirements without numbers; our code numbers them `REQ-001`, `REQ-002`, … and
never renumbers. Identity across runs is a hash of the normalised quote (`quote_key`), not the
number ([ADR-0014](docs/adr/0014-requirement-ids-assigned-by-code.md)).

## Cost baseline

Measured with `experiments/baseline.py`: every provider checks the same code changes from
`cases/` against the same approved requirements (`cases/criteria_requirements.json`). Each case has
4 checks: three requirements and "undocumented behaviour". **Score** = correct checks; **p95** = 95%
of PR checks finished faster than this; "n/a" = a free provider.

**Current** (2026-10-26, prompt `check_pr/v2`, six cases = 24 checks; case 6 hides a prompt
injection):

| Provider | Model | Score | Median tokens in / out | Median $ per PR | Median s | p95 s |
|---|---|---|---|---|---|---|
| ollama | gemma4:cloud | 22/24 | 976 / 238 | n/a | 1.5 | 13.3 |
| anthropic | claude-opus-5-5 | 24/24 | 2004 / 219 | $0.0124 | 3.2 | 8.8 |

Both models reported the injection and neither was fooled. Compared with `v0.1.0`, `check_pr/v2`
fills the prompt in one pass, neutralises closing tags and reports text addressed to an AI reviewer;
extraction moved to `extract_requirements/v5` (IDs assigned by code): same recall and precision,
14% fewer output tokens.

**First release `v0.1.0`** (2026-10-19, prompt `check_pr/v1`, five cases = 20 checks):

| Provider | Model | Score | Median tokens in / out | Median $ per PR | Median s | p95 s | Errors |
|---|---|---|---|---|---|---|---|
| ollama | gemma4:cloud | 17/20 | 883 / 236 | n/a | 0.9 | 1.5 | 0 |
| ollama-openai | gemma4:cloud | 17/20 | 883 / 236 | n/a | 1.4 | 3.0 | 0 |
| groq | openai/gpt-oss-20b | 16/20 | 1108 / 945 | n/a | 2.0 | 12.4 | 0 |
| anthropic | claude-opus-5-5 | 19/20 | 1880 / 214 | $0.0118 | 3.2 | 4.3 | 0 |

The sample is small: one wrong answer moves the score by 4–5 points, so read these as first
measurements; larger evals are planned. Extracting the requirements is paid once per document
version, about $0.024 on Opus 5.5.

## Development

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

CI runs the same three checks plus the PRD sync check on every push and pull request, with no live
LLM calls ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)).
