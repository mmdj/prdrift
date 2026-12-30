# PRDrift

[![CI](https://github.com/mmdj/drift-detector/actions/workflows/ci.yml/badge.svg)](https://github.com/mmdj/drift-detector/actions/workflows/ci.yml)

PRDrift checks a pull request against the requirements of its PRD (product requirements document).
It reads the PRD (`.docx` or Markdown), extracts the requirements with an LLM, and tells you for each
requirement whether the code change does it, misses it or breaks it. It also lists behaviour that
the PRD does not describe.

Status: release `v0.3.0` (milestone M3, [release notes](docs/releases/v0.3.0.md)). Today PRDrift
is a command-line tool and a local HTTP API that also takes GitHub webhooks and comments on the
pull request (tested on a sandbox repository).
Its state is kept in files under `data/` by default, or in PostgreSQL with
`PRDRIFT_STORAGE=postgres` (see "Run the database"); registered documents, approvals and the
history of checks need the database. Product requirements: [`docs/PRD.md`](docs/PRD.md);
architecture: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md); the flow as built:
[`docs/FLOW.md`](docs/FLOW.md).

## Run the demo

A page in the browser that shows PRDrift on a small invented shop: extract the requirements from its
PRD, break its pull request or edit any text, and ask a real model what is wrong.

```bash
uv run --env-file .env streamlit run demo/streamlit_app.py
```

The live calls need `ANTHROPIC_API_KEY` and cost about $0.0006 each. Without the key (and without
`--env-file .env`) the page still works and shows saved answers.

More about the page: [`demo/README.md`](demo/README.md).

## Quick start (CLI)

You need Python 3.14, [uv](https://docs.astral.sh/uv/) and git. The default LLM provider is
[Cloudflare Workers AI](https://developers.cloudflare.com/workers-ai/) (free daily allowance on
the Workers Free plan): put a PRDrift-only API token and the account id into `.env`
(`PRDRIFT_CLOUDFLARE_API_TOKEN`, `PRDRIFT_CLOUDFLARE_ACCOUNT_ID`, see `.env.example`). Groq and
Anthropic need a key in `.env` too (git-ignored). The default Anthropic model, Claude Opus 5.6,
requires 30-day data retention at Anthropic, except for organizations it approved for zero
retention; `--model claude-opus-5-5` has no such rule. [Ollama](https://ollama.com/) with
`gemma4:cloud` works with paid Ollama usage credits: install Ollama, start it and run
`ollama signin`.

```bash
uv sync
uv run python scripts/download_grammars.py
cp .env.example .env
```

The second command downloads the tree-sitter grammars (Python, C#, Java, JavaScript, TypeScript,
TSX, Go; about 36 MB, once per version of `tree-sitter-language-pack`) into its user cache. A check
reads them only from there and never from the network; a file in a language without a grammar is
cut into windows of lines.

Four commands; add `--provider` (`ollama`, `ollama-openai`, `groq`, `cloudflare`, `anthropic`) to
use another LLM provider for one run, and `--model` for another model of it. `cloudflare` is Cloudflare
Workers AI (free daily allowance; default `@cf/openai/gpt-oss-120b`, faster but weaker
`@cf/meta/llama-3.3-70b-instruct-fp8-fast`); it needs `PRDRIFT_CLOUDFLARE_API_TOKEN` and
`PRDRIFT_CLOUDFLARE_ACCOUNT_ID` in `.env` (see `.env.example`).

**Known limit of `groq` (free tier, `openai/gpt-oss-20b`):** it works for short PRDs such as the
demo shop, but a long PRD is not extracted. On a 24,000-character PRD (about 5,300 prompt tokens)
the model's answer broke the JSON schema in 3 runs of 3 (`json_validate_failed`), with answer
limits of 6,000 and 12,000 tokens alike, so the limit is not the cause. Its free tier also allows
8,000 tokens a minute, so checks right after each other can wait for a rate limit. Use
`cloudflare` (the default) for long documents.

The examples use the demo shop in [`cases/`](cases/): a small discount PRD
and six code changes against it, the same data the cost baseline below is measured on.

- **`ingest`** reads a PRD and extracts its requirements. The result is stored under `data/`, so a
  repeat with the same file, prompt, provider and model makes no LLM call. With
  `--name` it registers the PRD under that name for the webhook (see "Register a document").
- **`check`** checks a code change against the PRD's requirements: a saved diff (`--diff`) or a
  local repository (`--repo` with `--base` and `--head`). It runs `ingest` itself, so you can start
  with it.
- **`ledger`** sums every LLM call in the ledger per provider and model: tokens, $, time. The ledger
  is `data/ledger.jsonl`, or the table `llm_calls` with `PRDRIFT_STORAGE=postgres`.
- **`import-ledger`** copies `data/ledger.jsonl` into the table `llm_calls` once, when you switch
  to Postgres (see "Run the database").
- **`config`** shows the repository settings (see "Repository config").

```bash
uv run --env-file .env prdrift check cases/criteria.md --diff cases/case2.diff
```

The first run extracts the requirements and says `requirements: new`; a repeat reuses them. This is
a local trial: it checks every extracted requirement, while PR checks use only the accepted ones
(see "Approve the requirements").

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
`MISSING`, `CONTRADICTED` (the code does the opposite), `NOT_IN_THIS_PR` (set only by a person, never by the check; ADR-0024) or `NEEDS_DECISION` (a
person must decide). The last line is what this check cost.

## Run the API

```bash
uv run --env-file .env uvicorn prdrift.entrypoints.api.app:app
```

Open <http://127.0.0.1:8000/docs> for the interactive documentation. `GET /health` returns the
version; `POST /v1/checks` takes requirements (the JSON that `ingest` saves under `data/`) and a
diff, both **as text**, never as file paths, and returns the statuses, the run id, tokens and cost.
It gets no PRD text, so it cannot check that a requirement's quote is in the PRD: leave out the
requirements that `ingest` printed as `ungrounded`.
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

`POST /v1/webhooks/github` takes signed `pull_request` and `issue_comment` events, answers 202 at
once and runs the check in the background. A new or reopened PR, a push, "ready for review" and a
`/drift check` comment from the owner, a member or a collaborator start a check; drafts are skipped.
The same people can comment `/drift approve` and `/drift reject` (see "Approve the requirements").
The result is one visible PR comment. The same result updates it in place; a changed result folds
the old comment as outdated and adds a new one at the bottom of the conversation, so the newest
check is always the last one. A repeated delivery (GitHub's "Redeliver") answers `duplicate` and
starts nothing once its run has finished or while it is still running; the answer is in the server
log and in the HTTP response, which GitHub shows only when it calls the server itself, not through
smee. A delivery whose run failed, or whose run was lost with a stopped server (no end after 15
minutes), is accepted and runs again. A comment that is not a command is ignored before
the delivery is stored, so resending it gives `ignored`, not `duplicate`. The same diff against the
same PRD comes from the cache with no LLM call. A merged pull request is recorded (with the
database storage) and starts no check.

**Setup.** Two values in `.env`:

| Variable | What it is |
|---|---|
| `PRDRIFT_GITHUB_WEBHOOK_SECRET` | A random string; the same value goes into the webhook's Secret on GitHub. Without it the route answers 503 |
| `PRDRIFT_GITHUB_TOKEN` | A fine-grained personal access token for the checked repository only: Contents read-only, Pull requests read and write, Metadata read-only (set by GitHub). Without it every event that would be acted on gets 503 |

On GitHub: repository Settings → Webhooks → Add webhook, content type `application/json`, the same
secret, events "Pull requests" and "Issue comments".

**Local runs.** GitHub cannot reach 127.0.0.1, so a [smee.io](https://smee.io) channel relays the
events: put the channel URL in the webhook's Payload URL and run the relay next to the server. The
channel is public, so use it only with a test repository.

```bash
npx smee-client --url https://smee.io/{channel} --target http://127.0.0.1:8000/v1/webhooks/github
```

**Base branch.** `.prdrift.yml` and every linked PRD are read from the base branch (the branch the
PR goes into), never from the PR branch: a pull request cannot change its own settings or
requirements. A PRD must be Markdown and already merged there. Each check reads the branch's last
commit at that moment, so a change merged there after the PR was opened counts too. It starts no
check by itself: push to the PR or write `/drift check`. If GitHub does not return that commit, the
run fails and the PR keeps its last comment.

**The comment** (demo PRD and `case2.diff`, shortened):

> **PRDrift: PRD check** · PRD: docs/criteria.md
>
> | REQ-ID | Status | Reason | Evidence |
> |---|---|---|---|
> | REQ-001 | DONE | Orders 100 or more are multiplied by 0.9, applying a 10% discount. | return total \* 0.9 |
> | REQ-003 | DONE | Orders under 100 return the total without modification. | return total |
>
> **Undocumented behaviour:** None found.
>
> **Not implemented in this diff** (not an error, does not block the merge):
> - REQ-002: The code applies a percentage but does not cap the discount amount at 50.
>
> <sub>PRDrift · commit `1a2b3c4` · run `8691210b…` · `cloudflare/@cf/openai/gpt-oss-120b` · cost n/a (free provider)</sub>

**Large PRs and files left out** (ADR-0015). Lock files, generated output, binary files, Unity
scenes and prefabs and the paths in `ignored_paths` are never sent to the model. A PR that GitHub
refuses as one diff (`406`, about 300 files or 20 000 lines) is built from its list of changed
files (up to 3000), filtered the same way, and checked. A requirement that the check did not find
while such a file may hold it gets `NOT_VERIFIED` instead of `MISSING`, in its own section of the
comment that names the files PRDrift did not read. The file type decides what a file may hold: an
image counts for a `ui` requirement and never for a limit, an archive only for `data`, a compiled
program for none, a config or a file of an unknown type for all. So a PR that adds a logo still reports a
forgotten limit as `MISSING`.

A PR whose diff is still over 200 000 characters after that is checked on retrieved code (ADR-0025):
its kept files are read at the head commit, and each requirement is checked in its own LLM call on
the 20 parts of that code nearest to it (`PRDRIFT_CHUNKS_PER_REQUIREMENT`), found by the code search
model of `PRDRIFT_CODE_SEARCH_MODE` (Qwen3 on Cloudflare by default, so the code goes to Cloudflare).
The comment says so, its footer names the check calls and the answers taken from the cache, and it
does not judge undocumented behaviour, because no call saw the whole change. A kept file that cannot
be read at the head commit (over 1 MB, not UTF-8 text, a name like `a:notes.py`) joins the files
PRDrift did not read, so a requirement it may hold gets `NOT_VERIFIED`, not `MISSING`. If the search fails
(Cloudflare down or its free daily allowance used up), the comment says so in one line and
`/drift check` tries again; the answers already paid for are reused. The comment gives the reason in
PRDrift's own words: the provider's error text can name the account, so it goes to the server log only.

These problems give a short "check not run" comment instead, with no LLM call (every linked PRD
is read before the first one is checked, so a bad last PRD costs nothing either):

- a broken `.prdrift.yml`, one over 64 KB, or one that is not UTF-8 text or is a folder;
- a linked PRD file that is missing, empty or not Markdown, over 1 MB, not UTF-8 text, a folder,
  or a symlink that does not point to a file in the repository;
- a `document:` name that nobody registered;
- a PR whose every changed file is left out, so nothing is left to check.

A decision command that cannot be done (a name that no `documents` entry has, an id the newest
version does not have, `/drift approve` of a requirement whose quote is not in the PRD,
`/drift reject` without ids, a server with file storage, a document with no stored list yet) is
answered with "Nothing decided: {reason}" on top of the normal check, so a typo never hides the check. A decision stored before a later problem is still named in that comment.
If the check that follows the command fails, or a new push makes its result old, a short comment
answers the command without a result. If PRDrift stops before it reaches the command (GitHub down, a
broken `.prdrift.yml`), the comment says that nothing is decided and asks to send it again.

Any other failure publishes nothing more, a wrong token or GitHub being down included, because the PR
cannot fix it: the server log has the run id, repository and PR number, and a new push or
`/drift check` starts the check again.

## Run the database

PRDrift can keep its state in PostgreSQL with the
[pgvector](https://github.com/pgvector/pgvector) extension instead of `data/` files. The commands below start the database
locally in Docker. With `PRDRIFT_STORAGE=postgres` in `.env`, `prdrift ingest`, `prdrift check`,
`prdrift ledger` and the webhook keep their state in the database (run the migrations first, see
below): snapshots, requirements and decisions, the LLM ledger (`llm_calls`), the webhook delivery
ids (`webhook_deliveries`, deleted after 30 days when the server starts), the exact check cache
(`check_cache`), the history of webhook checks (`analysis_runs`, `run_document_checks`,
`requirement_statuses`: trigger, outcome, cost and each status with its diff quote, never the raw
diff), merged pull requests (`pull_request_merges`) and the id of the PR comment
(`pull_request_comments`). Two checks of one PR never run at the same time: the second waits for
the first (a Postgres advisory lock). The default `PRDRIFT_STORAGE=files` keeps the cache, ledger, deliveries and comment id in `data/`,
but no history, merges, registered documents or decisions. The copies of PRD
files read from a repository stay in `data/sources/` either way. You need
[Docker Desktop](https://www.docker.com/products/docker-desktop/) running.

Start it once (pick your own password; the port is open only on this machine, and the named volume
`prdrift-pgdata` keeps the data when the container is stopped or recreated):

```bash
docker run -d --name prdrift-db -e POSTGRES_USER=prdrift -e POSTGRES_PASSWORD={password} -e POSTGRES_DB=prdrift -p 127.0.0.1:5432:5432 -v prdrift-pgdata:/var/lib/postgresql/data pgvector/pgvector:pg17
```

Replace `{password}` with the password itself, without the braces, and put the same password in
`PRDRIFT_DATABASE_URL` in `.env`.

Stop and start it later (after a reboot, start Docker Desktop first):

```bash
docker stop prdrift-db
docker start prdrift-db
```

Create the tables (Alembic runs every migration in `alembic/versions/` that the database does not
have yet; the first one creates the tenant `local`, and `0008` turns on the pgvector extension):

```bash
uv run --env-file .env alembic upgrade head
```

Moving from files to the database? Copy the old ledger once, so `prdrift ledger` keeps its
history (it reads `data/ledger.jsonl` line by line, 500 lines per transaction; running it again
adds nothing twice):

```bash
uv run --env-file .env prdrift import-ledger
```

The check cache and the delivery ids are not moved: an old cache entry is only made again (one
paid check per PR on its next push), and GitHub does not repeat an old delivery.

The scripts in `experiments/` always write to `data/ledger.jsonl`, because their reports read that
file back after a run. With `PRDRIFT_STORAGE=postgres`, `prdrift ledger` shows the table only, so
their spending is not in it; see it with `PRDRIFT_STORAGE=files uv run prdrift ledger`.

`uv run --env-file .env alembic downgrade base` removes them again, with all their rows. To see
the SQL without running it, add `--sql`. To look at one table, run
`docker exec prdrift-db psql -U prdrift -d prdrift -c "\d+ requirements"`.

The database tests in `tests/integration/` need an empty database of their own: they migrate it
once per run, roll back every test's rows, and drop the tables at the end. Create it once and
name it in `PRDRIFT_TEST_DATABASE_URL` in `.env` (see `.env.example`):

```bash
docker exec prdrift-db createdb -U prdrift prdrift_test
uv run --env-file .env pytest tests/integration
```

Without that variable, or with the container stopped, the database tests are skipped with the
reason, so `uv run pytest` works without Docker. CI runs them on a PostgreSQL service container
and sets `PRDRIFT_TEST_DATABASE_REQUIRED=1`, which turns that skip into a failure.

## Register a document

Most teams keep their PRD in Word or Google Docs, not in the repository. Register it with PRDrift
once, and `.prdrift.yml` only names it ([ADR-0017](docs/adr/0017-registered-source-documents.md)).
Registered documents live in the database, so this needs `PRDRIFT_STORAGE=postgres` (see "Run the
database"):

```bash
uv run --env-file .env prdrift ingest cases/prd_discount.docx --name discounts
```

- The name is unique inside your tenant (one customer of PRDrift). Ingesting another file under the
  same name stores a new version of that document; the same file again changes nothing and makes no
  LLM call. An older version uploaded again (a reverted PRD) is a new version too, so the last
  upload is always the current text. A new version keeps the requirement ids of the one before
  (see "How requirement IDs work").
- Without `--name` the document is stored under its file name, without the folder:
  `prdrift ingest cases/prd_discount.docx` and `prdrift ingest ../cases/prd_discount.docx` are both
  the document `prd_discount.docx`. Two different files with one file name are then one document,
  so give each its own `--name`.
- A copy of a registered file under a new name becomes a document of its own. Its requirements are
  copied from the stored ones, with no new LLM call.
- A PR check of a `document:` entry loads the newest version and its decisions by name and reads
  no file from the repository. An unknown name gives a PR comment that names the entry, and no check
  runs. Only accepted requirements are checked (see the next section).

## Approve the requirements

The model extracts the requirements, and a model can misread a sentence, drop a flag or miss a
requirement. So a person decides on each extracted requirement, and PR checks use only the ones
that person accepted (PRD F-04, [ADR-0018](docs/adr/0018-per-requirement-decisions.md)). A
decision stays in force while its PRD sentence is unchanged: what was accepted is never asked
again, also in later versions of the PRD, and only new sentences wait. This needs
`PRDRIFT_STORAGE=postgres`; run `alembic upgrade head` after an update (decisions came with
revision `0002`).

- **From the CLI**, for a registered document, one question per waiting requirement:

  ```bash
  uv run --env-file .env prdrift approve discounts
  ```

  ```
  discounts version 2: 6 checked, 1 waiting, 0 not a requirement, 0 read anew, 0 lost, 0 without a quote in the PRD
  [1/1]
    new       REQ-008 | functional | - | Gift cards get no discount.
              quote: "Gift cards get no discount."
    [a]ccept, [r] not a requirement, [s]kip, accept [A]ll remaining, [q]uit: a
  saved: 1 accepted, 0 not a requirement, 0 still waiting
  ```

  After `r` it asks for an optional reason. `--all` also lists the accepted requirements and those
  marked "not a requirement". Without a console nothing is decided.

  To decide on given requirements with no questions, also on ones decided before (a changed
  mind):

  ```bash
  uv run --env-file .env prdrift approve discounts REQ-003 REQ-004
  uv run --env-file .env prdrift reject discounts REQ-006 --reason "a goal, not a rule"
  ```
- **In a pull request**, with a `document:` name or a `prd:` path from `.prdrift.yml` of the base
  branch:
  - `/drift approve {name}` accepts every waiting requirement of the newest version;
  - `/drift approve {name} REQ-003 REQ-004` accepts only those (spaces or commas between ids);
  - `/drift reject {name} REQ-006 a goal, not a rule` marks them "not a requirement", with an
    optional reason: never checked, never asked again.

  The command is the first line of the comment, at most 4,000 characters (about 400 ids); a longer
  one is ignored without an answer in the PR.

  The check then runs, and the comment starts with the ids that were decided; an id that has this
  decision already is not stored again. At M2 anyone with
  access to the repository (owner, member, collaborator) may decide; roles come at M7. A comment
  from anyone else does nothing, and `triggers.comment_command: false` turns every comment command
  off.

Accepted requirements are checked at once, even while others of the same version wait; the PR
comment lists the waiting ones under "Waiting for the PM", each with its PRD sentence and flags,
and its example commands use ids that really wait. A document with nothing accepted is not
checked. A `prd:` file is still extracted on the first run, so that there is something to decide
on.

Every requirement comes with the PRD sentence it was read from. When that sentence is not in the
PRD word for word, the model shortened it or invented the requirement: it is never checked and
cannot be accepted, also if it was accepted before. The PR comment lists it under "Quote not in the PRD", and
`/drift reject {name} {id}` stops listing it. Letter case, typography and Markdown marks do not
count as a difference.

Any change of the PRD extracts the whole document again, and the model may word an unchanged
requirement differently or drop it. That never switches a check off: while the PRD sentence is
the same, the accepted requirement stays checked. A new wording is shown as "new reading" with
what it changes (`/drift approve {name} {id}` takes it instead), and a dropped one as "lost"
(still checked; it can be rejected by its id). A changed mind is a new decision; the earlier ones
stay for the audit.

The default file storage keeps no decisions: there a check uses the newest list,
without the requirements whose quote is not in the PRD, and the comment says that nobody approved it.

## Requirements checklist

The living checklist of a document is its approved requirements with the latest status of each
(PRD F-45, [ADR-0010](docs/adr/0010-living-requirements-checklist.md)). It is built again on every
request from the stored list and the history of PR checks, and nobody edits it by hand. Like the
approval, it needs `PRDRIFT_STORAGE=postgres`.

```bash
uv run --env-file .env prdrift checklist discounts
uv run --env-file .env prdrift checklist discounts --out checklist.md
uv run --env-file .env prdrift checklist discounts --version 1
```

The first prints Markdown: a header with the document, its version and the counts per status, then
one table sorted by `REQ-ID` with the requirement, a short quote, the `critical` / `ambiguous` flags,
the status with its evidence, and the PR and time it came from. `--out` writes the same text to a
file as UTF-8, and `--version N` builds it for an older version (default: the newest).

Inside one PR only the newest check counts: if a later push removed the code, the PR no longer says
`DONE`. Between PRs, the status shown is the latest `DONE` or `CONTRADICTED`, because only these two
say what the code does: a later PR that does not touch a requirement (`MISSING`, or `NOT_IN_THIS_PR` set by a person) does not hide that it was
done. A requirement with no `DONE` or `CONTRADICTED` shows its latest other status, and one that no
check has judged shows `NOT CHECKED`. Open PRs count too, and
the Source cell says "PR #12 (not merged)" for a PR that is not merged yet: its code is not in the
product, so its status is a claim about a branch.

The PR comment shows the same checklist, folded, under the sections ("Requirements checklist
({name} v{N})"), with the run of this PR already in it. A change that only another PR made updates
the comment in place, and a comment too long for GitHub drops the checklist first, with a line that
names `prdrift checklist {name}`.

A version nobody decided on prints one line, "No approved requirements for {name}." An unknown
name, a version the document does not have, or a version asked for with `--version` that was never
approved is one line on stderr and exit code 1.

## Check a PR against its Jira card

A Jira card can be the requirements of its pull request, with no PRD file
([ADR-0021](docs/adr/0021-jira-card-as-first-tracker-source.md)). This is meant for cards written
to one template: only the section under the heading "Done when" is read (up to the next heading of
the same level), so "Process" or "Implementation notes" never become requirements. A card without
that section fails with one line and no LLM call. PRDrift only reads Jira: it never comments,
moves a card or changes a field. Comments, subtasks and free task text are not read yet.

1. Put the Jira login into `.env` (see `.env.example`):

   ```bash
   PRDRIFT_JIRA_BASE_URL=https://{site}.atlassian.net
   PRDRIFT_JIRA_EMAIL={email of the account PRDrift reads with}
   PRDRIFT_JIRA_API_TOKEN={API token of that account}
   ```

   Create the token at <https://id.atlassian.com/manage-profile/security/api-tokens>. A classic
   token can do everything its account can, so use an account that sees only the projects you
   check. The token never goes into `.prdrift.yml`, logs or error lines.
2. Register a card by hand, if you want to see its requirements first (needs
   `PRDRIFT_STORAGE=postgres`):

   ```bash
   uv run --env-file .env prdrift ingest --jira DRIFT-41
   uv run --env-file .env prdrift approve jira:DRIFT-41
   ```

   The card becomes the document `jira:DRIFT-41`. Its requirements are marked as AI-extracted from
   task text. A changed card is a new version; decisions on unchanged sentences stay.
3. Name the Jira project in `.prdrift.yml` on the base branch:

   ```yaml
   jira:
     project: DRIFT
   ```

4. Start the branch name with the card key: `DRIFT-41` or `DRIFT-41-add-cap`. On a PR event and on
   `/drift check` the server reads the card again, and the PR is checked against the card's
   accepted requirements only, instead of the `documents` entries; the comment names the entries
   whose paths the PR touches as not checked. Accept them in the PR with
   `/drift approve jira:DRIFT-41` (this works only on the PR whose branch links that card). The
   comment section is headed "Jira card: DRIFT-41, version N".

A key of another project, a key later in the name (`feature/DRIFT-41`) or a key glued to more
text (`DRIFT-41x`) links nothing: the branch name is written by the PR author, so only cards of the
configured project count. Without `jira:` in the config, Jira is never called. A card that is not
found, a card without "Done when" and a server without a Jira login each give one line in the PR
comment and no LLM call. Jira not answering or refusing the login is the server's problem: it is
logged, the PR keeps its last comment, and the delivery can be sent again from GitHub; a
`/drift approve` or `/drift reject` written then is stored and answered with a line that the check
did not run.

## Repository config

A repository keeps its settings in `.prdrift.yml`: which PRD covers which code, ignored paths,
critical categories, the budget per PR check and the triggers (PRD F-13). Every field is optional;
[`cases/prdrift.yml`](cases/prdrift.yml) is a commented example. Today the webhook uses `documents`,
`ignored_paths`, `triggers` and `jira` (see "Check a PR against its Jira card"); `critical_categories` and `budget_usd_per_pr` are checked but not
used yet.

```bash
uv run prdrift config --file cases/prdrift.yml
```

A `documents` entry names its PRD in exactly one of two ways, plus the `paths` of the code it
covers. Both fields, or neither, is an error:

```yaml
documents:
  - document: discounts      # a PRD registered with "prdrift ingest {file} --name discounts"
    paths: [src/pricing/**]
  - prd: docs/checkout.md    # a Markdown PRD in this repository, read from the base branch
    paths: [src/checkout/**]
```

A `prd:` file is stored as a document of this repository under its path, so `docs/a/pricing.md` and
`docs/b/pricing.md`, or the same path in two repositories, stay two documents.

The webhook reads the file from the base branch, so a pull request cannot change its own settings.
Anyone who can open a pull request in the checked repository can change the file, so it is read as
untrusted input: `yaml.safe_load` only; aliases, duplicate keys, deep nesting and unknown fields
fail; paths must stay inside the repository. A broken file gives one line per problem and exit
code 1.

### PRDrift checks its own PRs

This repository has its own [`.prdrift.yml`](.prdrift.yml): `jira: {project: DRIFT}`, one entry
`document: current-task` for `src/**` and `tests/**`, and `triggers.on_pull_request: false`, so only
a `/drift check` comment starts a check. A chosen task goes through a pull request like this:

1. Code on a branch named after the Jira card, `DRIFT-N-{slug}`, and open a pull request to `main`.
2. In the pull request, comment `/drift check`: the server reads the card and extracts the
   requirements of its "Done when" section. Accept them with `/drift approve jira:DRIFT-N`; the
   check runs right after. Later pushes are checked again with `/drift check`.
3. Squash merge.

Work without a card uses the fallback `current-task`: write the requirements as numbered plain
English sentences (like [`cases/criteria.md`](cases/criteria.md)) in a Markdown file outside the
repository, register them with `uv run --env-file .env prdrift ingest {file} --name current-task`,
use a branch without a card key, and accept them with `/drift approve current-task`.

No requirements file is committed: PRDrift reads the config from the base branch on purpose, and
the requirements come from the card or the registered document. The webhook needs this repository
in the GitHub token, a webhook with the same secret (see "GitHub webhook") and the Jira login in
the server's `.env`.

## Security

- PRDs, comments and PR diffs are untrusted data, never instructions (PRD F-17).
- Prompts are filled in one pass, and a closing tag such as `</diff>` inside the data is neutralised.
- A status gate checks the model's proof: a `DONE` whose quote is not in the code becomes
  `NEEDS_DECISION`; the model has no write tools.
- Regression case [`cases/case6.diff`](cases/case6.diff) hides an injection in a code comment; it
  must be reported, not followed.
- No secrets in files: keys live in `.env` (git-ignored) and never in `.prdrift.yml`.

## How requirement IDs work

The model returns requirements without numbers; our code numbers them `REQ-001`, `REQ-002`, … (three
digits or more, so `REQ-1000` follows `REQ-999`) and never renumbers. Identity across runs is a hash of the normalised quote (`quote_key`), not the
number ([ADR-0014](docs/adr/0014-requirement-ids-assigned-by-code.md)). With `PRDRIFT_STORAGE=postgres`
a new version of a document keeps the ids of its earlier versions: a requirement with the same
quote keeps its id, a new or edited one gets the next free number, and the number of a removed
requirement is never given to another one. The ids come from the accepted requirements first,
then from the ones nobody decided yet, so a requirement that comes back keeps the number people know. The
file storage numbers every version from `REQ-001`.

## Run the evals

An eval case is a PRD, sometimes with a pull request, and the answer PRDrift should give. The cases
are in [`evals/cases/`](evals/cases/). One command sends all of them through the same extraction and
check code the webhook uses and compares each answer with the expected one, by code, not by a model:

```bash
uv run --env-file .env python -m evals.run_evals
uv run --env-file .env python -m evals.run_evals --provider anthropic
uv run --env-file .env python -m evals.run_evals --case case6
```

It costs one LLM call per case (more for a PR over the size cap) and asks the model every time;
`--use-cache` takes a check made before from the exact cache. To compare prompts before changing the
default, run it once with `--check-prompt-version v3` or `--extraction-prompt-version v3` (a file in
`prompts/`) and once without. The run prints a report and saves it:

- `evals/results/{time}_{provider}_{model}/`: one JSON file per case with the whole answer, and
  `report.md` and `cases.csv` (one row per case: settings, tokens, dollars, time, right or not). Not
  in git.
- `evals/reports/{time}_{provider}_{model}.md` and `.csv`: the same two files, to commit. Only for a full
  measurement: all cases of `evals/cases/`, none of them failed, and no `--use-cache`.

The report has precision, recall and F1 for the extraction and for the drift found in the PRs, the
same numbers by status, by category and by group of cases, cost and latency, and what went wrong in
each case. Every share comes with its count and its exact 90% interval, because a few dozen
requirements leave a lot of room for luck. A case that could not be run (provider down) is named and
left out of the numbers, except the tokens and dollars it cost; an answer the product cannot use
counts as wrong.

To compare runs, print one line per provider, model, prompt version, code version and k (chunks of code
per requirement):

```bash
uv run python -m experiments.eval_summary
```

It shows recall, precision, the median and 90th percentile price of a checked PR, the median time and
the dollars per right case: everything the runs cost, failed calls too, divided by the cases with
nothing wrong. A free provider is shown as `free`. Runs with different cases, k, prompts or code
versions get a warning. It calls no model.

`--retrieval-only` measures the code search alone on the cases with labelled code and calls no LLM; no
case is labelled yet. `uv run --env-file .env pytest -m eval -s` does the full run as a test: it fails when
a case could not be run. CI never calls a model.

### Latest numbers

One run per model on 2026-12-28: 21 cases, 6 of them for extraction and 15 for the check of a code change.
In brackets: the exact 90% interval.

| | `gpt-oss-120b` on Cloudflare (free, the default) | Claude Opus 5.6 (paid) |
|---|---|---|
| Extraction: precision | 37 of 40 = 0.93 (0.82-0.98) | 37 of 37 = 1.00 (0.92-1.00) |
| Extraction: recall | 37 of 37 = 1.00 (0.92-1.00) | 37 of 37 = 1.00 (0.92-1.00) |
| Drift: precision | 19 of 20 = 0.95 (0.78-1.00) | 20 of 20 = 1.00 (0.86-1.00) |
| Drift: recall | 19 of 21 = 0.90 (0.73-0.98) | 20 of 21 = 0.95 (0.79-1.00) |
| Right statuses | 48 of 51 = 0.94 (0.85-0.98) | 49 of 51 = 0.96 (0.88-0.99) |
| Contradictions found | 6 of 8 = 0.75 (0.40-0.95) | 7 of 8 = 0.88 (0.53-0.99) |
| Right yes or no on undocumented behaviour | 6 of 15 = 0.40 (0.19-0.64) | 14 of 15 = 0.93 (0.72-1.00) |
| Median $ per checked PR | free | $0.0175 |
| Median seconds per checked PR | 11.5 | 2.7 |

Precision: how many reported gaps are real. Recall: how many real gaps are reported. A gap is a requirement
the code misses or breaks.

Weak spots: the default model accepted 2 of 8 contradictions as `DONE`, and it reported undocumented
behaviour in 9 of the 11 cases that have none. Opus 5.6 missed one contradiction, in a file with a syntax
error. The set is small, every code change in it is synthetic, and some cases also served to write the
prompt, so these are not blind numbers.

Full reports: [`gpt-oss-120b`](evals/reports/20261228T085733Z_cloudflare_@cf-openai-gpt-oss-120b.md),
[Claude Opus 5.6](evals/reports/20261228T092829Z_anthropic_claude-opus-5-6.md).

## Cost baseline

The first measurements, before the evals above existed: a script (`experiments/baseline.py`, in the git
history up to commit `41bfb3d`) let every provider check the same code changes from `cases/` against
the same requirements. Each case has
4 checks: three requirements and "undocumented behaviour". **Score** = correct checks; **p95** = 95%
of PR checks finished faster than this; "n/a" = a free provider.

**Before v3** (2026-10-26, prompt `check_pr/v2`, six cases = 24 checks; case 6 hides a prompt
injection):

| Provider | Model | Score | Median tokens in / out | Median $ per PR | Median s | p95 s |
|---|---|---|---|---|---|---|
| ollama | gemma4:cloud | 22/24 | 976 / 238 | n/a | 1.5 | 13.3 |
| anthropic | claude-opus-5-5 | 24/24 | 2004 / 219 | $0.0124 | 3.2 | 8.8 |
| cloudflare | @cf/openai/gpt-oss-120b | 19/24 | 918 / 774 | n/a | 9.8 | 16.3 |
| cloudflare | @cf/meta/llama-3.3-70b-instruct-fp8-fast | 13/24 | 886 / 208 | n/a | 6.6 | 12.5 |

The two Cloudflare rows were measured on 2026-11-20 with the same prompt and cases. Both models
reported the injection of case 6; their misses are behaviour reported that the code does not have,
and contradictions marked `DONE`. `gpt-oss-120b` is the Cloudflare default because of its score.

**Prompt `check_pr/v4`** (2026-12-08, the default since then; eight cases = 32 checks: case 7 has
a `SyntaxError` in the condition, case 8 is off by one). The model is offered four statuses only
(only a person sets `NOT_IN_THIS_PR`, ADR-0024), is told that a check the code never wrote is
`MISSING` and a value it writes wrong is `CONTRADICTED`, and that a requirement which limits
another one does not break it. Its examples come from other areas than the test cases. Cloudflare
`gpt-oss-120b`, 3 repeats: v4 scores 26/32 on repeat 1 with 84% of checks answered the same in
all repeats; v2 on the same eight cases scores 22/32 and 75%. The cases also served to write the
rules, so these are not blind numbers. An earlier `v3` (24/32, 81%) is not comparable: its
example repeated a requirement of the test cases. The table above is the six-case run with v2.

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
measurements. Extracting the requirements is paid once per document
version, about $0.024 on Opus 5.5.

## Development

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run lint-imports
```

`uv run mypy` checks the type hints in `src/` and `tests/`: strictly in `domain/` and
`application/`, with the default checks plus "every function is typed" in `adapters/` and
`entrypoints/`, and with the default checks in `tests/`, where every fake of a port in
`tests/fakes.py` names that port as its base class (settings in `pyproject.toml`).

`uv run lint-imports` checks the layers of `src/prdrift/`: a module may import only from the layers
below its own (`entrypoints` → `adapters` → `application` → `config` → `domain`), `domain` and
`application` import no I/O library such as httpx or SQLAlchemy, and nothing imports `experiments/`.

CI downloads the tree-sitter grammars, then runs the two ruff checks, mypy, the layer check, pytest and the PRD sync check on every push to
`main` and every pull request, with no live LLM calls
([`.github/workflows/ci.yml`](.github/workflows/ci.yml)).

### Embeddings (optional)

The product embeds only the code of a PR over the size cap, with the code search model of
`PRDRIFT_CODE_SEARCH_MODE` (see "Large PRs" above); PRD text is not embedded. The local Hugging Face
model (`src/prdrift/adapters/retrieval/`) serves the retrieval experiments in `experiments/`. Its
libraries, sentence-transformers and PyTorch for the CPU, take about 0.7 GB, so they are an optional
group that CI does not install:

```bash
uv sync --extra embeddings
```

The model comes from `PRDRIFT_EMBEDDING_MODEL` (default `BAAI/bge-m3`, ADR-0022; see `.env.example`)
and is downloaded on first use into the Hugging Face cache. `uv run pytest` leaves out the test that
loads this model. Run it by hand after a change of the model or its adapter; it takes about 40
seconds (and a download of about 2.3 GB the first time):

```bash
uv run pytest -m real_model
```

A plain `uv sync` removes the group again. One test sends a real request to Cloudflare Workers AI;
run it by hand after a change of that embedder:

```bash
uv run --env-file .env pytest -m real_cloud
```
