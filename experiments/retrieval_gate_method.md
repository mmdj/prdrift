# Retrieval gate: how to find the best setup (method)

Status: accepted by the owner, 2026-12-10; finished 2026-12-16, result in section 8 and ADR-0025.
Gate of DRIFT-49, PRD F-10, ADR-0022 re-opened.
**Code of the rejected setups:** BM25, hybrid and two-step search, three of the four rerankers, the
quote query variant, held-out set (a) with `swe_bench_tasks.py` and the Colab scripts that embedded it
were removed after the decision.
They are at the git tag `retrieval-gate-full`; check it out to repeat their numbers. The text below
describes the whole search as it was done. Voyage rerank-3 stays for a possible audit of a whole
repository.
Cards: DRIFT-86 (tooling), DRIFT-87 (held-out sets), DRIFT-88 (screen, confirm, decision).

## 1. Starting point

- Gate: recall@5 >= 0.95 per language (en, he), from the miss-cost test (r_min, B = 0.05, D = 0.9).
- First recall run (2026-12-09, `experiments/code_retrieval.py`, pool = 809 chunk texts of
  src/prdrift at ba6755a, query = requirement text): bge-m3 en 0.90 / he 0.80, MiniLM en 0.85 / he 0.50.
- Dev pool from the screen on: 819 chunks. The pool is keyed by file, symbol and text, so the same
  text in two files is two chunks with their own path and name (809 runs kept the first file's path
  for the copies, which the header format and two-step search read). The vector cache is keyed by
  text and stays valid.
- bge-m3 misses: places 12, 12, 21, 24, 34, 125. Most are "near" (12-34), one is a real meaning
  failure (C13 he, 125).
- Data: 20 single-chunk + 8 multi-chunk positives per language. One pair = 0.05 of recall@5.

## 2. What can change (the levers)

Goal (owner, 2026-12-10): the best **method** for any PRD and any code, not the best numbers on
our pairs. Every lever below is a rule that applies to any customer's code (how a chunk is shown,
how a query is built, how vectors are searched); nothing is tuned to particular chunks. The method
is chosen on our pairs, then checked on many other PRDs and codebases (stage 2).

Two tracks (owner, 2026-12-10):
- **English track (main):** search runs in English. A non-English requirement, card comment or
  chat line is first translated to English by the LLM; the best English or code embedding model
  searches. Most PRDs in the target market are written in English; Hebrew comes in comments.
- **Multilingual track (only if it earns it):** the requirement is searched as written, with a
  multilingual model. It becomes a customer setting only if its numbers are close to the English
  track; otherwise Hebrew is handled by translation alone.

Every lever is tagged with where its cost falls: **E** = a new embedding of the pool (minutes of
CPU or an API call), **O** = offline on cached vectors (seconds, free), **L** = LLM calls.

| # | Lever | Values to try | Cost | Why it may help |
|---|---|---|---|---|
| L1 | Embedding model | see section 3 | E | the main suspect: bge-m3 is a general text model, not a code model |
| L2 | Chunk text | raw text; header `path :: symbol` + raw text | E | the model sees the file and function name, the words a requirement uses |
| L3 | Query language | original (en / he); he translated to English by the LLM | L (one call per requirement, cached) | he is 0.10 below en on every model; code is English |
| L4 | Query content | requirement text; + PRD quote; + LLM keyword expansion (likely names of functions and files) | L for expansion | Part 2 will send the quote anyway; expansion bridges words to identifiers |
| L5 | Search method | dense only; BM25 only; hybrid (Reciprocal Rank Fusion of both) | O | exact identifiers are where dense search is weak |
| L6 | Reranker on top-30 | none; bge-reranker-v2-m3; Qwen3-Reranker-0.6B; cloud: voyage rerank-3, Cloudflare bge-reranker-base | O + CPU or API | reads query and chunk together; often fixes places 6-30 |
| L5b | Two-step search | chunks directly; files first (rank files by their best chunk), then chunks inside the top files | O | a requirement often names the area (comments, webhooks) better than the function |
| L7 | Chunks shown (k) | 5; 10; 20 | O to measure, but L to re-run the miss-cost test | coupled with r_min; only as the last step |

Fixed on purpose (changing them after seeing results would be tuning to the test):
the threshold 0.95, the pool (whole repository), the pairs file, the chunker.
A "realistic pool" (only the files of one PR) may be reported as a second line, never as the gate.

## 3. Candidate embedding models (checked on the web 2026-12-10)

| Model | Where | Price | Notes |
|---|---|---|---|
| BAAI/bge-m3 | local, Cloudflare | free | baseline, 8k tokens, multilingual |
| Qwen3-Embedding-0.6B | local, Cloudflare `@cf/qwen/qwen3-embedding-0.6b` | free | newer multilingual model (100+ languages), instruction-aware, code in training |
| voyage-code-4 | Voyage API | $0.12 / M tokens (free tier on Voyage accounts) | code-specialised, released 2026-08, trained on issue-fixing PRs; Hebrew queries not documented |
| voyage-4 | Voyage API | $0.06 / M tokens | general multilingual, control for voyage-code-4 on Hebrew |
| Qwen3-Embedding-4B | local | free, slow on CPU | only if 0.6B is close and the trend says size helps |
| paraphrase-multilingual-MiniLM | local | free | dropped: 0.50 on Hebrew, not a code model |

Left out: jina-code-embeddings (CC-BY-NC, not usable in a paid product), EmbeddingGemma-300m
(512-token input, our chunks are up to ~1,000 tokens), Gemini Embedding 2 / OpenAI / Cohere
(general models; voyage-4 stands in for "a strong paid general model"; add one only if voyage-4
beats voyage-code-4, which would say "general beats code-specialised" for our data).
One whole run on the pool is about 250k tokens, so every paid model costs cents.

## 4. Method: wide screen, prune, confirm on fresh data

The risk with 20 pairs is the winner's curse: try 100 setups on the same 20 pairs and one will
reach 0.95 by luck. So the search and the proof use different data.

### Stage 0 - tooling (no new numbers)

- `code_retrieval.py` saves vectors per (model, chunk-text format) to a git-ignored cache keyed by
  the chunk text hash, and queries per (model, query variant). Everything marked O in section 2 is
  then computed from the cache with no model calls.
- More metrics per setup: recall@5, recall@10, recall@20, MRR, median and worst place. With 20
  pairs, recall@5 moves in steps of 0.05; MRR and places show progress that recall hides.
- Cost per setup: seconds per PR of 300 chunks, dollars per 1,000 PRs, and "code leaves the
  machine: yes / no" (BYOK and privacy matter to customers).

### Stage 1 - wide screen on the current pairs (the dev set)

- Before the screen, delete the vector cache (`experiments/results/vector_cache/`) and embed on an
  otherwise idle machine: the cache keeps the time it took, and the "seconds per PR" column comes
  from it.
  **Changed (owner, 2026-12-11):** the cache was kept, not deleted: the times per text stored in it (bge-m3 about 0.5 s, Qwen3-0.6B about 1.0 s,
  809 chunks each) were measured locally on 2026-12-10. Only texts missing from the cache are
  embedded and timed. The seconds-per-PR column is an estimate either way: stage 2 recomputes the
  cloud time from the local/Cloudflare ratio.

1. Embed the pool: 4 models (bge-m3, Qwen3-0.6B, voyage-code-4, voyage-4) x 2 chunk formats (L2)
   = 8 pool embeddings.
2. Queries: 3 variants (original, he->en translation, + keyword expansion), plus the quote variant
   once the pairs have quotes. Translation and expansion: one LLM call per requirement, cached.
3. Offline grid: 8 pools x 3 query variants x 3 search methods (L5) = 72 setups, seconds each.
4. Rerankers (L6) only on the 5 best setups of step 3: 2 local rerankers x 5 = 10 more setups.
   **Added (owner, 2026-12-11, after the step 3 grid and before any reranker run):** two cloud
   rerankers on the same setups, Voyage rerank-3 (rerank-2.5 has no free tokens; rerank-3 has
   200 million an account) and bge-reranker-base on Cloudflare Workers AI (free daily allowance;
   it reads at most 512 tokens of query and chunk, so the end of a long chunk is not seen). They
   take reranker work off this CPU; both send code off the machine.
5. Prune: keep the Pareto front (no other setup is both better on quality and cheaper), quality =
   MRR and recall@10 on the weaker language. Name at most 3 finalists **in writing** before stage 2.

**Finalists (owner, 2026-12-12), two modes of at most 3 each.** Reports:
`experiments/results/code_retrieval_20261211T185854Z.md` (grid),
`code_retrieval_20261211T201105Z.md` (Cloudflare reranker), `code_retrieval_20261212T000558Z.md`
(Voyage rerank-3), `code_retrieval_20261212T071113Z.md` (local bge-reranker-v2-m3). The stop rule
fired: free setups reached 0.95 on both languages. All finalists use the header format and the
dense method; "keywords" queries cost one LLM call per requirement, not in the cost columns yet.

- **Free mode** (no money, code may stay on the machine):
  1. Qwen3-Embedding-0.6B, keywords: recall@5 1.00 / 1.00, MRR 0.95 / 0.94 (en / he); 400 s per PR
     on this CPU, over the 300 s limit, so stage 2 measures it on a GPU.
  2. bge-m3, keywords: recall@5 0.95 / 0.95, MRR 0.84 / 0.84; 148 s per PR, the only local setup
     inside the limit on this CPU.
  3. voyage-4, keywords: the paid comparison the stop rule keeps (numbers below).
- **Paid mode** (money does not matter, speed and quality do; code goes to Voyage):
  1. voyage-4, keywords: recall@5 1.00 / 1.00, MRR 1.00 / 0.97; 38 s per PR.
  2. voyage-code-4, keywords: recall@5 1.00 / 1.00, MRR 0.95 / 0.97; 29 s per PR, the fastest
     embedding. It may have seen set (a) in training, so set (b) is its fair check.
  3. voyage-4, original queries: recall@5 1.00 / 0.95, MRR 1.00 / 0.89; no LLM call per
     requirement, so the fastest end to end, with Hebrew at the threshold.
- Not finalists: voyage-4 + rerank-3 (no better than voyage-4, ~2.5 s more per requirement);
  bge-m3 hybrid + rerank-3 (as good as voyage-4, slower, sends code away too); voyage-code-4 in
  the free mode (costs more, MRR lower than voyage-4); BM25 (0.90). Cloudflare bge-reranker-base
  and local bge-reranker-v2-m3 lowered every setup they reranked. Voyage rerank-3 never lowered
  recall@5: if bge-m3 falls below 0.95 on held-out sets, it is the add-on to try.
- The rerankers on Qwen3-Embedding-0.6B (keywords, header format, dense), the 20 requirements with one
  right chunk; the seconds are those of the Hebrew run, 30 chunks per requirement:

| Model | Hebrew, top 5 | English, top 5 | Both, top 20 | Seconds per requirement |
|---|---|---|---|---|
| none | 20 of 20 | 20 of 20 | 20 of 20 | 0 |
| bge-reranker-base (Cloudflare) | 19 of 20 | 19 of 20 | 20 of 20 | 0.6 |
| bge-reranker-v2-m3 (this CPU) | 18 of 20 | 20 of 20 | 20 of 20 | 25.7 |
| Voyage rerank-3 | 20 of 20 | 20 of 20 | 20 of 20 | 2.3 |

  With bge-m3 hybrid, Voyage rerank-3 lifted Hebrew from 18 of 20 to 20 of 20. On the 8 Hebrew
  requirements with several right chunks, Voyage rerank-3 on Qwen3 put every chunk in the top 5 for
  5 of 8 instead of 4 of 8.
- Seconds per PR exclude Voyage's free-tier waits but were measured with free-tier batch sizes;
  the dev set is too small to tell MRR 0.97 from 0.95 (one or two requirements), so only the
  held-out sets can rank the paid-mode finalists.

### Stage 2 - confirm on held-out sets (many PRDs and codebases)

- **Seen before freezing (2026-12-10).** While the tooling was built, one tool-check run of the
  whole grid for bge-m3 and MiniLM was read on the dev pairs (hybrid lifted English to 0.95 and
  dropped Hebrew to 0.30; the header format lifted English MRR from 0.67 to 0.76). So the
  held-out pairs are chosen by fixed rules, not by hand: set (a) takes SWE-bench Verified tasks by
  seeded random sampling (seed and filter written in the set file), and the answer keys of
  set (b) are written from the code and its history only, before any setup runs on them.
  A second tool check (the same day) printed one row by accident: voyage-code-4, raw, original
  query, dense, on the dev pairs (recall@5 en 1.00 / he 0.95). The same rules hold for it: no
  setup is picked or dropped on dev-pair numbers, only on the frozen held-out sets.

- Before stage 1 results are read, build held-out pairs files from **other repositories**, pinned
  to commits, frozen and never used for tuning: (a) issue -> code pairs from SWE-bench Verified
  (several Python repositories: the issue is the requirement, the functions its fix changed are
  the implementing chunks); (b) our own project outside PRDrift (slova: a vocabulary cards page
  and a small server, JavaScript) with a "human PRD": short, general phrases, not detailed,
  written like a real product owner would; the detailed spec of that project is used only to
  build the answer key (which code implements which requirement), never as the PRD. Runs of 2-3
  hours are accepted; the cloud embedding time is extrapolated from the local/Cloudflare ratio
  measured on the same chunks of this repo. The full check with the LLM judge runs on both sets.
  Hebrew texts are translated and checked.
- **Set (c) cancelled (owner, 2026-12-11).** It needed one more codebase that may be sent to an outside
  model, and none was available. The held-out step uses sets (a) and (b) only. `--local-only` (no request leaves the machine; LLM rewrites only from an
  earlier run) stays: it is the tool for any later set whose code must not leave the machine.
- The quote variant (L4) is screened on set (a) only, and only in English: each of its pairs
  carries the full issue text as `quote_en` (the issue is English, so there is no `quote_he`).
  Set (b) carries no quote, because its human PRD lines are the whole text, and the dev pairs
  have none; on them, and in Hebrew everywhere, that variant gives no rows (the report notes it).
- Set (a), built and frozen 2026-12-11 (DRIFT-87 Part 1): `experiments/data/heldout_a_swe_bench_pairs.json`,
  25 pairs (21 single-chunk, 4 multi-chunk) from 6 repositories (requests, flask, seaborn, pytest,
  pylint, xarray; sphinx left out at 5,086 chunks), each searched in its own package at its base
  commit (231-2,764 chunks). Chosen by `experiments/swe_bench_tasks.py` (seed 87); the rule, the
  texts written before the answers were opened, and the five changes made by the pair check are in
  the file's description. Only the pool was built on it; no setup has been run on it.
- Cost of set (a), measured 2026-12-11: every task has its own commit, so the 25 pools together
  hold 16,789 distinct chunk texts (17,208 chunks with their file and name), not ~2,000. At the
  measured 0.5 s a text for bge-m3 on this CPU (149.7 s per 300 chunks) that is about 2.3 hours
  per local model and chunk format, both formats ~4.7 hours. So the finalists' held-out run
  embeds set (a) on a rented cloud GPU or through the
  Voyage API for the Voyage models; the vectors are cached, so it is paid once.
  Voyage estimate (2026-12-12): the dev pool took about 200 tokens a chunk, so set (a) in the
  header format is about 3.4 million tokens per Voyage model (voyage-4 ~$0.20, voyage-code-4
  ~$0.41 at list price, inside the free tokens). Without a payment method Voyage allows 10,000
  tokens a minute, about 5.5 hours per model; with one, the limits are far higher.
- Set (b), built 2026-12-11 (DRIFT-87 Part 2): `experiments/data/heldout_b_slova_pairs.json`, a
  human PRD for the slova project written in Hebrew first (English is its translation),
  before the code was opened; 26 requirements (B26, the vaguest, added by the owner): 9
  single-chunk, 12 multi-chunk or global, 5 negatives (the split came out of the code, the plan
  was 15/5/5). Its code is a frozen copy with
  SHA-256 per file; the page's script is cut into windows, as for a client, and a function
  split between two windows counts as found in either (`also_contains`). The pool has 74
  chunks, so set (b) is the easy end of the held-out sets; read its numbers beside set (a).
- English words inside Hebrew requirements are anchors: they match the code's names and English
  comments, so BM25 and hybrid on Hebrew lean on them. Set (a) keeps an English word only where
  its English text has it and Israeli teams write it in English (3% of the Hebrew words); the dev
  pairs hold 9%, some of them code names (an environment variable, status names). So Hebrew
  numbers of the dev pairs may look better than Hebrew in a real PRD; compare the dev and
  held-out Hebrew gaps with this in mind.
- voyage-code-4 was trained on issue-fixing PRs, so on set (a) it may have seen the answers; set
  (b) is the fair check for it.
- Local Qwen3-Embedding-0.6B is measured for quality first; only if it is a finalist, its speed is
  checked on Cloudflare on a small sample.
- **Deferred (review 2026-12-12): the audit view is not run in this gate; see section 7.**
  Audit view (owner, 2026-12-10): a whole-repository code <-> PRD audit has no 5-minute PR limit,
  so the same held-out runs also report the finalists with k = 20 and a reranker, without a time
  filter, with cost and time scaled to 300 requirements and 10,000 chunks. It decides whether a
  setup is good enough for an audit, apart from the PR gate; it reuses the cached vectors.
- Run the finalists of both modes once on it. The gate decision uses the held-out numbers; the dev numbers
  are reported beside them (**changed, review 2026-12-12:** the dev pairs and set (b) decide, set
  (a) carries no weight; see section 7). Each number gets a bootstrap 90% interval (with 20 pairs, 20/20 still
  means "at least about 0.86"), so the report says how sure the result is. **Changed (owner,
  2026-12-12):** recall@5 gets the exact (Clopper-Pearson) 90% interval instead, a column of the
  code_retrieval.py report: a bootstrap of 20 hits out of 20 gives 1.00-1.00, so it cannot say
  "at least about 0.86"; the exact interval does. A lower end of 0.95 at 90% needs about 59
  single-chunk pairs without a miss, so with 9-21 pairs the gate can fail on the interval but
  never prove a pass.

### Stage 3 - only if no finalist passes

- Try k = 10 or 20 (L7) with the best finalist, then re-run the miss-cost test for that k (132
  calls) before using it: r_min was measured for 5 chunks.
- Still failing: Part 2 is built with "retrieval as a hint" (the requirement-to-code mode with a
  price warning, deferred idea "large diff modes"), or an agent search, which is a new ADR.

## 5. Budget and stop rules

- Money: at most $2 of API calls for all stages (Voyage free tier first). LLM calls for
  translation and expansion go to Anthropic, one model for the whole screen (the free Cloudflare
  quota ran out on the first try): 56 calls for the dev pairs cost $0.27 (2026-12-10), and each
  saved rewrite is never asked again.
- Time: stage 0 about half a day, stage 1 one evening of runs, the held-out pairs about 2 hours
  of writing; stage 2 takes hours of embedding for set (a) (on a rented cloud GPU or through
  Voyage, see "Cost of set (a)") and minutes for set (b).
- Stop early: if a free setup passes 0.95 on both languages in stage 1, the paid models stay in
  the screen only as a comparison, and stage 2 confirms the free one first.
- Language scope: if the English track with translation clearly wins, Hebrew search is dropped from
  the gate and the product rule becomes "every non-English text gets an English search text, made
  once and cached".

## 6. Decisions written before the runs

- Finalists: at most 3, named after stage 1 and before stage 2. **Changed (owner, 2026-12-12):**
  two modes (free and paid) of at most 3 each, named in stage 1 step 5.
- Threshold 0.95 per language, unchanged; held-out numbers decide. **Changed (review 2026-12-12):**
  the dev pairs and set (b) decide, by the rule in section 7.
- A setup that sends code to a new provider needs the owner's yes before it becomes the default,
  even if it wins.

## 7. Decisions after the held-out runs (review 2026-12-12)

Set (a) was run on all five finalists (recall@5 0.48-0.76, no finalist near 0.95) before this
review. The miss analysis showed why: its code is the base commit, before the fix, so the
implementing chunk does not yet hold the behaviour the requirement describes (seaborn-3069), and
the whole package is searched. That is bug localization, a developer-help task, not PRDrift's:
a PR check searches only the PR's changed code, which already holds the implementation.

- Set (a) -> its numbers stay recorded (stage 2 notes, reports `code_retrieval_20261212T105548Z`,
  `T112614Z`, `T114118Z`, `T173636Z`), marked as measuring a task outside the product; they carry
  no weight in the gate. The judge is not run on it (its hit run would show pre-fix code). Reason:
  an honest record of a measurement mistake, found and explained.
- Gate rule -> a setup passes when recall@5 >= 0.95 per language on the dev pairs and on set (b)
  ("not contradicted"), and the judge on set (b) shows no problem; the exact 90% interval is
  always reported beside it. Reason: with 9-21 pairs a lower end of 0.95 needs about 59 pairs
  without a miss, so the threshold can be refuted but never proven on these sets; the threshold
  itself is unchanged.
- Chunks shown in a large PR (k) -> decided by the judge on the dev pairs with `--chunks-shown 20`,
  by this rule written before its numbers: k = 20 for both modes if, against the k = 5 run, the
  false MISSING share on hit runs (a_hit) grows by at most B = 0.05 and d_neg stays >= D = 0.9 in
  both languages; otherwise k = 5 in the paid mode and k = 10 in the free mode. Reason: at k = 5
  all parts of a multi-chunk requirement reach the model in 5 of 12 set (b) requirements
  (voyage-4), at k = 20 in 10 of 12, while 20 chunks cost about 4x the tokens and may confuse the
  model. The k = 20 judge runs on the dev pairs only (132 calls), as stage 3 says.
- Audit mode (find each PRD requirement's implementation in the whole code; not found = not
  done; several chunks judged together) -> deferred until after the prototype (M7). It is not a
  PRD feature. Reason: PR
  checking is the product; the audit needs more than a retrieval setting (assembly of multi-chunk
  solutions, the model's accuracy with 20-30 chunks) and no measurement of it is needed now.

## 8. Result (2026-12-16)

The gate is closed. The decision and its numbers are in ADR-0025.

- k = 20 in both modes. Against the k = 5 run (`miss_cost_20261209T193346Z`), the k = 20 run on the
  dev pairs (`miss_cost_20261216T180623Z`, 132 calls) moved a_hit from 0.00 to 0.00 in English and
  from 0.00 to 0.05 in Hebrew (limit B = 0.05), and d_neg stayed 1.00 in both. Hebrew is exactly at the
  limit: one false CONTRADICTED (C20) in 20 calls.
- `NEEDS_DECISION` with the right code shown is not in a_hit: 9 of 40 calls at k = 5 and 10 of 40 at
  k = 20, all because the quote check did not find the model's quote.
- The judge on set (b) at k = 5 (`miss_cost_20261213T101629Z`): d_neg 1.00 in both languages, a_hit
  0.11 en / 0.22 he (B07 in both, B12 in Hebrew). These are model errors with the code shown, so
  they do not count against the search.
- The judge saw one requirement per call, so retrieved code is checked one requirement per call too.
  All 28 dev requirements with 20 chunks each would not fit into one check (ADR-0025, Options).
- The free mode fails recall@5 on set (b) (7 of 9) and passes at the k it will use. Reading the
  threshold at the shown k, not at 5, was settled only now; section 7 implied it with k = 10 for the
  free mode.
- Models (owner, 2026-12-16): voyage-4 in the paid mode, Qwen3-Embedding-0.6B in the free mode, bge-m3
  as its fallback. Cloudflare's Qwen3 vectors are not compared with the local ones yet (DRIFT-49).

## 9. The judge on real search results (DRIFT-95 Part 1, 2026-12-17)

- Why: in section 8 the 19 other chunks were random neighbours and top-ups. A real search returns the
  20 most similar chunks, which may confuse the model more, and Hebrew had passed exactly at the limit.
- What: `search_ranking.py` saved the top 50 of the Qwen3 search (dense, header, keywords) on the dev
  pairs; `miss_cost.py --ranking --chunks-shown 20` showed the top 20 in shuffled order, one requirement
  per call. 76 calls, report `miss_cost_20261217T201005Z`.
- Rule, written before the run: k = 20 stays if a_hit grows by at most 0.05 against the k = 5 run and
  d_neg stays at 0.9 or more, in both languages. **Passed:** a_hit 0.00 / 0.00, d_neg 1.00 / 1.00
  (en / he).
- `NEEDS_DECISION` with the right code shown: 8 of 40 calls (9 at k = 5, 10 at k = 20 with random
  neighbours).
- Multi-chunk requirements: all parts found for 6 of 8 in both languages, no false alarm in 12 calls. For
  G02 and G03 only some parts were found, and 3 of 4 calls said `DONE`. The requirements
  are built, so the answer is true, but the model did not see all of the code: a half-built one could
  get `DONE` the same way. The rule does not measure this, and four calls are too few for a share.
- Not judged: the voyage-4 search, and set (b) at k = 20.

## 10. The search as the product will run it (DRIFT-95 Part 2, 2026-12-18/19)

**Keyword filter.** The LLM's keywords are kept only when they name something in the code (rules written
before the run, Jira DRIFT-95 "Decisions"): every word part of a keyword (`split_into_words()`) must be a
word of the compared code; a part found in more than 25% of the chunks of the pair's whole codebase is
generic and ignored; a keyword of generic parts only is dropped; a query left without keywords is the
English text alone. Two comparisons, the search itself always over the whole codebase: (1) the whole
codebase, (2) a PR simulation, only the files that hold the right chunks.

- Kept: dev pairs 190 / 183 of 209 keywords against the codebase, 152 / 142 against the files (en / he);
  set (b) 113 / 111 of 163 / 161 and 97 / 94. No query lost all its keywords.
- recall@20 (en / he), no filter -> codebase -> files: Qwen3 dev 1.00 everywhere, set (b) 1.00 everywhere;
  voyage-4 1.00 everywhere on both sets; bge-m3 dev 1.00 -> 1.00 -> 1.00 / 0.95 -> 0.95 -> 0.95, set (b)
  1.00 everywhere.
- **Rule passed:** the filter lowers recall@20 for no model, set, language or comparison, so DRIFT-49 may
  use it as a config switch.
- **No gain shown:** at 5 and 10 chunks it is neutral for Qwen3 and voyage-4 and hurts bge-m3 against the
  files (dev recall@5 0.95 -> 0.85 in both languages; set (b) Hebrew recall@5 0.78 -> 0.67 in both
  comparisons). The sets are small, and in the files comparison the files were picked by the right answer.
- Reports: `code_retrieval_20261218T154538Z` (dev, local models), `T154605Z` (set (b), local),
  `T154734Z` and `T154841Z` (voyage-4).

**Qwen3 through Cloudflare** (ADR-0025, decision 7). `CloudflareEmbedder` with `QWEN3_ON_CLOUDFLARE`:
requirements as `queries` with the measured instruction, code as `documents`, at most 32 texts a request.

- recall@20 1.00 / 1.00 on the dev pairs and on set (b), the same count as the local weights. Every other
  number matched too: MRR 0.95 / 0.94 on the dev pairs, recall@5 0.78 / 0.78 on set (b), and the same
  requirements (B03, B17) at the same places outside the top 5. **Check passed: the free mode keeps
  Qwen3.**
- Time: 17.8-18.3 s per 300 chunks (the estimate was about 12 s; the local model takes 464 s on a
  desktop CPU). List price about $1-2 per 1,000 PRs of that size; free within the daily allowance.
- Reports: `code_retrieval_20261219T062106Z` (dev), `T062126Z` (set (b)).
