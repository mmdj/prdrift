# ADR-0022 — BAAI/bge-m3 is the default embedding model; paraphrase-multilingual-MiniLM is the fallback

**Date:** 2026-12-02 · **Status:** accepted · **PRD:** 2.18.0 (F-10, NFR-11, R-5) ·
**Related:** ADR-0002 (architecture style), ADR-0008 (language-agnostic code analysis),
ADR-0013 (port files and config checks) ·
**Amended by:** ADR-0025 (2026-12-16: measured on code; code search gets its own models) ·
**Amended:** 2026-12-24 (where the model is used now, see the end of Decision)

## Context

Retrieval over code and PRD sections (F-10, M3) turns texts into vectors with an embedding model
and finds the closest ones. Requirements and comments come in Hebrew, English and Russian, and the
code is in English, so the model must put a requirement and its translation close together and
keep a near miss with almost the same words ("the discount has no cap") further away (R-5).

The `Embedder` port (`application/embedder.py`) and a local adapter that runs any Hugging Face
model on the CPU through sentence-transformers (`adapters/retrieval/sentence_transformers_embedder.py`)
exist; the model name is configuration (`PRDRIFT_EMBEDDING_MODEL`). This ADR picks the default.

## Measurement

`experiments/embedding_models.py` on `experiments/data/embedding_pairs.json`: 32 requirement
lines whose meaning comes from `cases/criteria.md` and the PRD, written first in Hebrew (Hebrew
terms, not English loanwords), translated into English and Russian, each with a near-miss
distractor in all three languages. For each line the model looks for its translation among the
translations and the distractors of all lines (64 candidates). Every text is embedded in the
query role, because matching two translations is a symmetric task.

Run 2026-12-02 on an Intel CPU with 28 logical CPUs, Windows 11, Python 3.14.7, torch 2.15.0+cpu,
sentence-transformers 6.3.0; no network after the first download; a second run gave the same
numbers.

| Model (revision) | Licence | Size on disk | Max input | Vector | Texts/s | en→he | en→ru | he→en | he→ru | Distractor wins |
|---|---|---|---|---|---|---|---|---|---|---|
| `BAAI/bge-m3` (`5617a9f`) | MIT | 2293 MB | 8192 tokens | 1024 | 30 | 0.94 | 1.00 | 1.00 | 1.00 | 1 of 96 |
| `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (`e8f8c21`) | Apache-2.0 | 480 MB | 128 tokens | 384 | 240 | 0.97 | 0.97 | 0.94 | 0.94 | 1 of 96 |
| `intfloat/multilingual-e5-small` (`614241f`) | MIT | 493 MB | 512 tokens | 384 | 250 | **0.72** | 0.97 | 0.91 | 0.88 | 7 of 96 |

Cells en→he … he→ru are top-1: the share of lines whose translation came first. "Distractor
wins" counts the pairs (32 per language) where the near miss was at least as close as the true
translation. On 32 pairs one miss moves top-1 by 0.03, so 0.94 against 0.97 is noise; 0.72
against 0.97 is not.

## Options

- **multilingual-e5-small:** small and fast, but the weakest on Hebrew: an English requirement
  finds its Hebrew translation first in 72 % of cases, and Hebrew near misses beat the true line
  5 times out of 32. Hebrew is the language PRDrift is built for (NFR-11), so it is rejected.
- **paraphrase-multilingual-MiniLM-L12-v2:** as good as bge-m3 on these short lines and 8 times
  faster, but it reads only the first 128 tokens of a text, about one or two lines of code, and
  silently drops the rest. F-10 embeds whole functions, classes and PRD sections, so most chunks
  would be judged by their first lines.
- **bge-m3:** at least 0.94 in every direction and 1.00 in three of the four, though not first
  everywhere (en→he 0.94 against 0.97 for MiniLM, a gap of one pair, within the noise); reads
  up to 8192 tokens; MIT licence. Its costs: 2.3 GB on disk and the same in memory for its float32 weights, and 30 short texts per
  second on this CPU, so about 3–4 seconds per 100 short texts (longer chunks take longer).

## Decision

- **`BAAI/bge-m3` is the default** (`config.DEFAULT_EMBEDDING_MODEL`). The choice weighs two
  needs, not one top score: good Hebrew retrieval (0.94 or more in every direction, against 0.72
  for e5-small) and room for a whole code chunk (8192 tokens, against 128 for MiniLM). It is the
  only candidate that meets both.
- **This choice is a hypothesis for code until it is measured on code.** Before retrieval feeds
  the PR check, the set gets requirement ↔ code-chunk pairs and a minimum quality the default
  must reach; a model that misses it is not used there.
- **`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` is the fallback**, set with
  `PRDRIFT_EMBEDDING_MODEL`, for a machine that cannot hold 2.3 GB for the model or needs the
  speed. It is fit only for short texts (requirements, short PRD paragraphs); code chunks longer
  than 128 tokens are cut.
- **Vectors of two models, or of two revisions of one model, are never compared.** Every stored
  vector keeps the name of its model and its exact revision (the Hugging Face commit hash of the
  loaded snapshot), because the same name can get new weights; the `Embedder` port has
  `model_name` today and gains the revision with the vector tables. The pgvector column size
  follows the model (1024 for bge-m3, 384 for MiniLM), and a new model or revision means
  embedding the stored texts again. Comparing vectors of different sizes raises
  `VectorSizeError`.
- The models run locally on the CPU: no text leaves the machine for embeddings, and there is no
  per-call price.

**Amendment (2026-12-24): where these models are used now.** The PRD section vectors were removed
(migration `0015`, ADR-0023), and the code search has models of its own (ADR-0025), so bge-m3 and
MiniLM run only in the experiments, through `SentenceTransformersEmbedder` and
`PRDRIFT_EMBEDDING_MODEL`. No flow of the product loads a local model, so a small machine needs no
fallback to run PRDrift; MiniLM is only the smaller choice for an experiment on short texts. The
revision is on the `Embedder` port since the vector tables came (`model_revision`), and it stayed
there after they were removed: no table stores vectors today. The rule holds for any vectors a later
change stores: name and revision next to each one, and two models or two revisions never compared.

## Re-check when

- a new multilingual model appears that claims better Hebrew retrieval or a smaller size;
- a language is added to the requirements or the comments (NFR-11);
- retrieval recall falls in the evals (F-16, AP-9);
- the code chunker exists (F-10): add requirement ↔ code-chunk pairs to the set, because this
  measurement covers short sentences only, and long chunks cost more time per text;
- the cloud worker gets its memory limit (M6–M7): if 2.3 GB for the model does not fit, the
  fallback becomes the default there, measured again.

## Consequences

- The optional `embeddings` dependency group stays; the first run downloads about 2.3 GB into the
  Hugging Face cache (`HF_HOME` can move it to another disk).
- The test marked `real_model` loads bge-m3 and takes about 40 s when it is cached; it runs only with
  `uv run pytest -m real_model`.
- The E5 prefix logic in the adapter stays: it costs nothing and keeps E5 models usable through
  configuration.
