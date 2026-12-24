# ADR-0023 — The server embeds through Cloudflare Workers AI; the local model stays for development, evals and zero egress

**Date:** 2026-12-06 · **Status:** accepted (owner, 2026-12-06) · **PRD:** F-10, NFR-7, NFR-11, F-44 ·
**Amended:** 2026-12-15 (decision 4: the sections of a PRD are an exception), 2026-12-19 (PRD
section vectors removed, see decision 4), 2026-12-24 (decision 4: one model per index) ·
**Related:** ADR-0003 (cost layer), ADR-0007 (AWS account timing), ADR-0013 (port files and
config checks), ADR-0022 (default embedding model), PRD OQ-11 (code text only in memory) ·
**Amended by:** ADR-0025 (2026-12-16: code is searched with Qwen3 through Cloudflare, or with Voyage in
the paid mode; PRD sections stay on bge-m3)

## Context

ADR-0022 chose `BAAI/bge-m3` and runs it locally on the CPU through sentence-transformers. On the
owner's laptop that is fine. On the cloud worker (M7, ECS or App Runner, ADR-0007) it means a
2.3 GB model, about 0.7 GB of PyTorch in the image, and 3–4 GB of RAM for every worker, more than a
small instance has; the first rough measurement (2026-12-04, DRIFT-47) took 77 s for 50 functions
on the CPU, plus 11 s to load the model. Under OQ-11 the code of every PR is embedded again in
every run, so this time is paid on every check.

Cloudflare Workers AI serves the same model as `@cf/baai/bge-m3` (docs read 2026-12-06):

- `POST https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/@cf/baai/bge-m3`,
  `Authorization: Bearer {token}`; up to 100 texts per request; 3000 requests a minute for text
  embeddings; a context window of 60,000 tokens for the whole request, not per text (100 code
  chunks of about 4000 characters, 105,281 tokens, were refused with HTTP 413 on 2026-12-06); `truncate_inputs` is false by default, so a text
  that does not fit is an error, not a silent cut.
- $0.012 per million input tokens (1075 neurons per million). The free 10,000 neurons a day
  (about 9.3 million bge-m3 tokens) are shared with every other Workers AI call of the account,
  the LLM checks included. When they run out, a call fails with HTTP 429, code 3036
  ("Account limited") until 00:00 UTC.
- Cloudflare is already the default LLM provider (`PRDRIFT_LLM_PROVIDER=cloudflare`), so with the
  default setup the diff reaches the same company already.

The `Embedder` port exists, so a second adapter is the second implementation the port was made
for (AP-3).

## Options

- **Local only (today).** No text leaves the machine, no per-call price; but the worker needs
  3–4 GB of RAM and a large image, and every check waits for the CPU.
- **Cloudflare only.** A small worker and no model in the image; but development, evals and the
  tests would need the network and a token, and a zero-egress client (F-44) could not use it.
- **Both behind the port, chosen by configuration (chosen).**

## Decision

1. **Two embedders, one port.** `SentenceTransformersEmbedder` (local) and `CloudflareEmbedder`
   (`adapters/retrieval/cloudflare_embedder.py`, httpx, no SDK). `PRDRIFT_EMBEDDER` picks one:
   `local` (default) or `cloudflare`; an unknown value, or `cloudflare` without
   `PRDRIFT_CLOUDFLARE_API_TOKEN` and `PRDRIFT_CLOUDFLARE_ACCOUNT_ID`, stops the process at start
   with one line (ADR-0013).
2. **Where each one runs.** The cloud worker (M7) uses `cloudflare`. Development, the unit tests,
   the evals and a zero-egress setup (F-44) use `local`. The server switches only after the gate
   in point 7 is met.
3. **Vectors of the two providers are never compared.** The cloud model gets its own name,
   `cloudflare:@cf/baai/bge-m3`, and a revision label set in code (`cloudflare-2026-12`), because
   Cloudflare does not publish the commit of its weights and runs them on other hardware. Stored PRD
   sections are searched only with vectors of the same name and revision (the existing
   `EmbeddingModelKey`); a switch embeds the sections again, which costs cents.
4. **One run, one embedder.** A run that cannot reach Cloudflare (429, 5xx, timeout) fails like
   an LLM provider that is down: the run is `failed` and can be sent again. It never falls back to
   the local model in the middle of a run, because its query and its chunks would then come from
   two models.
   **Amendment (owner, 2026-12-15): an ingest that cannot embed the sections of a PRD goes on.** It
   logs a warning and stores no vectors, and the next ingest of the document embeds them. No check
   reads the sections yet, so a PR must not lose its check over them; and nothing is mixed, because
   no other model steps in. When a check starts to read them, this exception is decided again.

   **Amendment (owner, 2026-12-19): the PRD section vectors are removed.** No check ever read them:
   the PR check gives each requirement its verbatim PRD quote and the code the search found
   (ADR-0025). The table `snapshot_sections` is dropped by migration `0015`, and `PRDRIFT_EMBEDDER`
   with it, so decision 1 now names only the code search embedders of ADR-0025, the stored sections of
   decision 3 no longer exist, and the 2026-12-15 exception of decision 4 has nothing left to cover.
   The local `SentenceTransformersEmbedder` stays for the experiments. Decisions 3 and 4 hold again for
   any vectors a later change stores.

   **Amendment (2026-12-24): the rule is one model per index.** "One run, one embedder" was written
   when every text had the same model. Now the code search has a model of its own per mode
   (`PRDRIFT_CODE_SEARCH_MODE`, ADR-0025), so the rule reads: an index is embedded and searched with
   one model and one revision, and a run never switches that model halfway. The code enforces it:
   `SearchEmbedders` refuses two models, and `PullRequestCodeIndex` refuses a question of another
   model. A run whose embedder fails still ends as `failed` and can be sent again, with no fallback;
   the PR comment says in one line that the code search failed.
   Decision 2 changes with it: the server, development and the evals use the embedder of the mode, the
   unit tests use fakes, and the local model serves the experiments. A code search inside a
   zero-egress setup (F-44, Later) is not built.
5. **No silent cut.** Requests send `truncate_inputs: false` and hold at most 100 texts and
   50,000 characters, which stays under 60,000 tokens because a character is at most about one
   bge-m3 token. The chunker keeps every chunk at 4000 characters or less (DRIFT-47), far below
   60,000 tokens, so a text that is too long is a bug and is reported as one.
6. **Customer code never uses the free allowance.** The free 10,000 neurons are for the owner's
   own repositories and the sandbox. A customer's code is embedded only on a paid Workers plan, and
   Cloudflare is named in Annex 3 of that customer's DPA as a sub-processor for embeddings, as it
   is for the LLM checks (`04_learning/prdrift_dpa_template.md` already says "free tiers never for
   customer code").
7. **Gate before the server switches.** Through the new adapter, `experiments/embedding_models.py`
   must reach the ADR-0022 bar on `experiments/data/embedding_pairs.json` (top-1 of 0.94 or more in
   every direction), and the time of a small, a medium and a large PR is measured locally and
   through Cloudflare (DRIFT-77 part 2, next to DRIFT-47 part 2). If the cloud model is worse on
   Hebrew, the server keeps `local`, and this ADR is amended.

8. **Embeddings are in the ledger.** ADR-0003 records every LLM call; an embedding call is not
   an LLM call but costs money too. A run that embeds writes one ledger entry for its embeddings:
   provider, model, how many texts, input tokens and cost (0 for `local`), so a run's cost and a
   later `budget_usd_per_pr` include them. When Cloudflare does not return a token count, the entry
   says the count is estimated and how. Added to DRIFT-77 part 2 by the owner (2026-12-06).
   *As built (2026-12-24):* a run writes one entry per role, so at most two: the search queries and
   the code. A run that embeds nothing writes none.

## Consequences

- The cloud worker image needs neither PyTorch nor the model: the `embeddings` dependency group
  stays optional and is not installed there.
- The token in `PRDRIFT_CLOUDFLARE_API_TOKEN` needs the "Workers AI" permission it already has
  for the LLM checks; no new secret.
- On the free plan a busy day of LLM checks can use up the allowance that embeddings need, and
  the other way round; the run then fails with code 3036, and the log says so.
- A test marked `real_cloud` sends one real request; it runs only by hand, like `real_model`.
- The ledger gets entries that are not LLM calls; `prdrift ledger` and the cost of a run must
  show them apart from the LLM calls, so the two costs can be compared.

## Re-check when

- Cloudflare changes the bge-m3 model, its price or its limits;
- the worker gets enough memory anyway (then local saves the per-call price and the network);
- a customer asks for zero egress (F-44): that setup is `local` by this ADR already.
