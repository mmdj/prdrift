# ADR-0025 — Code for a requirement is found by dense search with keyword queries, 20 chunks, and a model per mode

**Date:** 2026-12-16 · **Status:** accepted (owner, 2026-12-16) · **PRD:** F-10, NFR-7, NFR-11 ·
**Amended:** 2026-12-17 (the judge on real search results confirms 20 chunks), 2026-12-19
(Qwen3 through Cloudflare checked, keyword filter measured), 2026-12-19 (decision 9: PRD section
vectors removed), 2026-12-24 (PRD F-10 follows this ADR) ·
**Related:** ADR-0015 (large PR diff), ADR-0022 (default embedding model), ADR-0023 (embedder on
the server), ADR-0024 (`MISSING` with a reason)

## Context

A PR over the size cap does not fit into one prompt, so the check must pick the code for each
requirement. ADR-0022 chose `BAAI/bge-m3` on short sentences and called the choice "a hypothesis
for code until it is measured on code", with a minimum quality to reach before retrieval feeds the
PR check. This ADR closes that gate. The method, its levers and every change to it are in
`experiments/retrieval_gate_method.md`.

## Measurement

**Data.** The dev pairs: requirements of PRDrift itself against its code at `ba6755a` (819 chunks),
20 single-chunk and 8 multi-chunk requirements and 10 negatives, in English and Hebrew. Set (b):
another project with a human PRD written in Hebrew first, frozen before any run (74 chunks), 9
single-chunk and 12 multi-chunk requirements and 5 negatives. Set (a), from SWE-bench Verified, has
no weight: its code is the commit before the fix, so it measures finding the place of a bug, not a
PR check (best recall@5 there: 0.76).

**The threshold came first.** An LLM judge (`gpt-oss-120b`, check prompt v4) answered for the same
requirement with its code shown and with it left out. With at most 0.05 extra false alarms per
requirement allowed, recall must be at least **0.95 per language**.

**First run (2026-12-09), requirement text as the query.** recall@5: bge-m3 0.90 en / 0.80 he,
MiniLM 0.85 / 0.50. The gate failed, and the method search started.

**Finalists after the search** (dense search, `path :: symbol` line above the code, keyword
queries). Single-chunk requirements found, the same count in both languages unless split en / he:

| Model | Dev, top 5 | Dev, top 20 | Set (b), top 5 | Set (b), top 10 | Set (b), top 20 |
|---|---|---|---|---|---|
| `voyage-4` | 20 of 20 | 20 of 20 | 9 of 9 | 9 of 9 | 9 of 9 |
| `Qwen3-Embedding-0.6B` | 20 of 20 | 20 of 20 | 7 of 9 | 9 of 9 | 9 of 9 |
| `bge-m3` | 19 of 20 | 20 / 19 of 20 | 7 of 9 | 8 of 9 | 9 of 9 |
| `voyage-code-4` | 20 of 20 | 20 of 20 | 7 / 6 of 9 | 8 of 9 | 9 of 9 |

Requirements that live in several chunks, every part among the chunks shown (en / he):

| Model | Dev, top 5 | Dev, top 20 | Set (b), top 5 | Set (b), top 20 |
|---|---|---|---|---|
| `voyage-4` | 5 / 5 of 8 | 7 / 7 of 8 | 5 / 4 of 12 | 10 / 10 of 12 |
| `Qwen3-Embedding-0.6B` | 5 / 4 of 8 | 6 / 6 of 8 | 4 / 4 of 12 | 9 / 9 of 12 |
| `bge-m3` | 4 / 4 of 8 | 6 / 6 of 8 | 2 / 2 of 12 | 10 / 9 of 12 |

**How many chunks to show.** The rule was written before the run: show 20 if, against 5 chunks, the
share of false alarms with the right code shown (`a_hit`) grows by at most 0.05 and the share of real
gaps caught (`d_neg`) stays at 0.9 or more, in both languages.

| Judge run | `a_hit` en / he | `d_neg` en / he |
|---|---|---|
| Dev pairs, 5 chunks (2026-12-09) | 0.00 / 0.00 | 1.00 / 1.00 |
| Dev pairs, 20 chunks (finished 2026-12-16, 132 calls) | 0.00 / 0.05 | 1.00 / 1.00 |
| Set (b), 5 chunks (2026-12-13) | 0.11 / 0.22 | 1.00 / 1.00 |
| Dev pairs, 20 chunks of a real search (2026-12-17, 76 calls) | 0.00 / 0.00 | 1.00 / 1.00 |

**Amendment (2026-12-17): the judge on real search results.** In the first three runs the chunks
beside the right one were chosen at random, from the same files first. A real search puts the most similar chunks there,
which could confuse the model more. So the judge ran again on the top 20 of the Qwen3 search (dense,
header format, keyword queries), with the same rule, written before the run: **20 chunks stay**. The
search missed no requirement completely, so every one was asked.

- Every single-chunk requirement reached the model. 32 of the 40 calls were `DONE` and 8 were
  `NEEDS_DECISION`, because the quote check did not find the model's quote; those are not false alarms.
- All parts of 6 of the 8 multi-chunk requirements were among the 20: 11 of 12 calls `DONE`, one
  `NEEDS_DECISION`.
- **For the other two, only some parts were found, and the model still said `DONE` in 3 of 4 calls.**
  Here the answer happens to be true, because the code does implement both requirements. But the
  model did not see all of it, so a requirement that is only half built could get `DONE` the same way.
  The rule does not measure this, and four calls are too few for a share.

**Amendment (2026-12-19): the search as the product will run it.**

- **Qwen3 through Cloudflare gives the same search as the local weights** (decision 7): recall@20 1.00 in
  both languages on the dev pairs and on set (b), with the same places of the right chunks, so the free
  mode keeps Qwen3. It takes 17.8-18.3 s per 300 chunks, not the estimated 12 s, still far below the
  300 s limit. The adapter change named under Consequences is built: `CloudflareEmbedder` sends Qwen3
  requirements as queries with the measured instruction and code as documents, at most 32 texts a request.
- **Dropping keywords that are not names in the code** lowers recall@20 for no model, set or language,
  compared with the whole codebase or with the files that hold the code. It may be a configuration
  switch. It shows no gain either, and with bge-m3 it lowers recall@5 against the files (0.95 -> 0.85 on
  the dev pairs), so it is not a reason to change the decisions. The method is in
  `experiments/retrieval_gate_method.md`, section 10.

**What the numbers do not prove.**

- The judge checked **one requirement per call**. The numbers say nothing about one prompt that holds
  many requirements and the chunks of all of them.
- The samples are small. The exact 90% interval is 0.86–1.00 for 20 of 20, 0.78–1.00 for 19 of 20
  and 0.72–1.00 for 9 of 9. The threshold is "not contradicted", not proven: that needs about 59
  requirements without a miss.
- The rule for 20 chunks passed exactly at its limit in Hebrew: one false `CONTRADICTED` in 20
  calls. One more would have failed it. On real search results (2026-12-17) there was none.
- Only the Qwen3 search was judged on its real results, and only on the dev pairs. The voyage-4 search
  of the paid mode was not.
- On set (b) the judge was wrong in 1 of 9 English and 2 of 9 Hebrew calls with the right code in
  front of it. Search cannot fix that; it is a weakness of the check prompt or its model.
- The free mode misses the threshold at 5 chunks on set (b) (7 of 9) and passes only at 10 or more.
  We read the threshold at the number of chunks the model is shown, because it was derived from "the
  code is in the prompt or it is not".
- Top 20 of 74 chunks is more than a quarter of set (b), so its last column is weak evidence. The
  dev pool of 819 chunks is the stronger test for 20.

## Options

- **Hybrid search (BM25 + dense).** Lower than dense search for the voyage-4 and Qwen3 finalists.
  BM25 alone finds 0.90. Rejected.
- **A reranker.** The two open ones (bge-reranker-base, bge-reranker-v2-m3) lowered recall@5 or MRR
  (how high the right chunk stands) in every setup; Voyage rerank-3 did not beat voyage-4 alone and
  adds about 2.5 s per requirement. Rejected.
- **`voyage-code-4` in the paid mode.** Twice the price of voyage-4 and worse on set (b). Rejected.
- **`bge-m3` in the free mode.** Already built on both embedders, and at 20 chunks nearly as good as
  Qwen3. It ranks the right chunk lower and stands at the threshold in Hebrew (19 of 20). Kept as the
  fallback.
- **All requirements in one call, as the check of a small PR does.** With 20 chunks each, the 28 dev
  requirements need 347–370 different chunks, 332,000–379,000 characters, over the limit of 200,000
  for one check. 10 chunks do not fit either (209,000–237,000); 5 do (110,000–125,000). Searched over the
  whole repository, so a smaller PR needs less. Not measured by the judge, and it does not fit:
  rejected.
- **Groups of requirements that fit the limit.** Fewer calls, but the judge has not measured it. Open for
  later.
- **10 chunks in the free mode, 5 in the paid one.** A quarter to a half of the tokens, but at
  least half of the multi-chunk requirements of set (b) reach the model incomplete.
  It was the plan if the 20-chunk rule failed.

## Decision

1. **The gate is closed: retrieval may feed the PR check**, with the method below.
2. **Search text.** The requirement in English (translated when it is not) plus 3–8 code keywords
   from one LLM call, made once per requirement and cached. Finalist queries used prompt
   `rewrite_query/v1`.
3. **Chunk text.** A `path :: symbol` line, then the code.
4. **Search.** Dense only: no BM25, no reranker.
5. **Chunks shown: 20 per requirement in both modes**, a configuration value.
   **When the check uses retrieved code, each requirement is checked in its own call**, as it was
   measured. A PR under the size cap is still checked in one call with its whole diff.
6. **Model per mode.** Paid mode: `voyage-4`. Free mode: `Qwen3-Embedding-0.6B`, through Cloudflare
   on the server; with it, the query carries the task instruction that was measured
   (`QUERY_INSTRUCTIONS` in `experiments/retrieval_models.py`). On the server the code then goes to
   Cloudflare, as it already does for the LLM check with the default provider; a zero-egress setup
   (F-44) embeds locally.
7. **Check before Qwen3 is switched on.** It was measured with local weights. The vectors from
   Cloudflare must first give the same recall on the dev pairs and on set (b). If they do not, the
   free mode uses bge-m3 with 20 chunks, and this ADR is amended.
8. **The paid mode is never a silent default.** It sends code to Voyage, a new third party. It
   needs the owner's separate yes and a line in the customer's DPA first.
9. **PRD sections keep bge-m3** (ADR-0022). Code and sections are searched apart, and vectors of two
   models are never compared.
   **Amendment (owner, 2026-12-19):** the PRD section vectors are removed (migration `0015`): no
   check read them. Only code is embedded now; the rule that two models' vectors are never compared
   stays.

## Consequences

- **PRD F-10 changes** (PRD 2.22.0, 2026-12-24). It promised hybrid search with BM25 and RRF, a
  reranker and one default model for code and PRD sections. It now says what this ADR decides: dense
  search over code only, 20 chunks per requirement and a model per mode, for a PR over the size cap.
- A large PR costs one LLM call per requirement: 28 requirements are 28 calls. The free Cloudflare
  quota allowed about 52 such calls a day, so about two PRs of that size. Each call carries about four
  times more code than with 5 chunks, and a chunk that two requirements need is sent twice.
- A call that sees one requirement cannot tell which behaviour no requirement describes: it would list
  the other requirements' code. So the "undocumented behaviour" part of the comment is left out for
  such a PR, and the comment says so.
- Embedding the code of 1,000 PRs of 300 chunks with voyage-4 costs about $5–11 at list price.
  Cloudflare charges $0.012 per million tokens for Qwen3, the same as for bge-m3 (read 2026-12-16).
- Qwen3 takes about 400 s for 300 chunks on the owner's CPU, over the 300 s limit. Through Cloudflare
  we expect about 12 s. This is an estimate from bge-m3, which took 573 s locally and 17 s there for
  the same 312 chunks, not a measurement.
- The Cloudflare adapter needs a change: its Qwen3 endpoint takes queries and documents as separate
  fields, at most 32 texts each, with its own default instruction, which must be overridden.
- A multi-chunk requirement can still reach the model incomplete (2–3 of 12 on set (b)), and the
  model may say `DONE` without the missing part (see the amendment). A proposal for it is in
  `experiments/spread_requirements_method.md`.

## Re-check when

- the first customer PRs or new labelled pairs give about 59 single-chunk requirements: measure
  again, because only then can the threshold be proven;
- the check prompt or the check model changes: the 20-chunk rule passed at its limit;
- Cloudflare changes or drops the Qwen3 model, or Voyage replaces voyage-4.
