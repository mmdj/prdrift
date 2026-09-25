# ADR-0006 — System One decision models (Jev, Laya): where they may help, how they are evaluated

**Date:** 2026-09-24 · **Status:** accepted · **Amends:** ADR-0003 §3.1 · **PRD:** 2.1.0

## Context

ADR-0003 deferred the choice of an external triage service (Jev) to week 18. A second candidate
appeared: **Laya** (Convai Innovations, open weights, Apache 2.0, released 2026-09-18). Both are
"System One" decision models: text + question in, typed decision with a probability out
(Choice / Score / yes-no), no text generation. Facts checked on 2026-09-24:

| | Jev (TypeSafe AI) | Laya (Convai Innovations) |
|---|---|---|
| Access | Closed API, early access since 2026-09-15; via TypeSafe API, Requesty (marked experimental), Vercel AI Gateway, B.AI | Open weights on Hugging Face, `pip install laya`, self-hosted |
| Price | $0.042 / 1M input tokens, output free | $0 per token; hosting cost (GPU recommended) |
| Latency | 70–500 ms | 33 ms on a GPU; one third-party CPU test reported ~49 s warm predict |
| Zero-shot | Works without training | ~0.36 without fine-tuning; needs 2–5k labelled examples + per-domain temperature calibration |
| Many options | Good (0.87 on 77 labels) | Degrades above ~20 options (0.43 on 77 labels) |
| Context | Not published | 512 tokens (English), 1024 (multilingual, 322M) |
| Hebrew | Not published | Multilingual checkpoint only; the English checkpoint is confidently wrong on non-Latin scripts (Hebrew: accuracy 0.06 at confidence 0.96) |
| Stated weaknesses | Arithmetic, dates, distracting context, **adversarial input**; not for security-sensitive decisions | Jailbreak / guardrail detection only ~0.76 |

Cost estimate at portfolio scale (300 PRs/month × 20 requirements × 10 code chunks ≈ 60k
decisions ≈ 24M tokens): Jev ≈ $1/month; an always-on GPU for Laya ≈ hundreds of dollars/month.
Laya does not reduce cost at our volume; its value is **zero egress** — decisions made inside the
client's perimeter, which matters to the regulated buyer.

## Decision

1. **No adoption before week 18.** Both products are under two weeks old; the ADR-0003 criteria
   (alive and stable, independently measured, beats our own classifier on our data, fallback exists)
   still apply.
2. **Insertion points** (the only places such a model may be used), each a pre-filter that keeps
   work away from the generative LLM:
   - **Relevance filter:** does this code chunk concern this requirement? (yes/no, highest volume)
   - **Comment filter:** does this tracker comment carry a decision or a requirement change, or is
     it noise? (yes/no, Hebrew included)
   - **Triage:** cheap or expert tier for this requirement? (Choice, ADR-0003 §3.1)
3. **Never used for:** the quality gate (deterministic only, ADR-0003 §3.2); prompt-injection
   defence or any security decision; findings, quotes or explanations.
4. **Week 17 survey grows from half a day to one day.** Named candidates: Jev, Laya-Multilingual,
   own deterministic rules, own embedding classifier (pgvector), a small local model via Ollama,
   provider-native routing features, anything new by then.
5. **Additional week-18 criteria** on top of ADR-0003 §3.1:
   - Laya latency **measured on the owner's CPU** (i7-14700K, no GPU); if unusable, Laya is
     evaluated only for the zero-egress vision item;
   - Jev Hebrew quality measured on our Hebrew eval cases;
   - total cost including hosting, not per-token price only;
   - Laya fine-tuning conflicts with PRD NG-7. Allowed only as a bounded experiment (≤ 1 day, free
     GPU notebook), with labels produced for free by the eval-case generator (it knows which chunk
     belongs to which requirement).
6. **Port only when justified:** a `DecisionModel` port is introduced at week 18 only if at least
   two implementations actually ship (AP-3). Until then the insertion points are plain functions
   (`is_relevant`, `is_decision_comment`, `triage`).
7. **Product vision (Later):** a zero-egress mode in which decision models run inside the client's
   perimeter (PRD F-44).

## Consequences

- The cost story stays honest: savings come from not calling the LLM, measured on the eval set; no
  claim that an open model is "free".
- The week-17 survey is a day longer; week 18 has a concrete comparison table.
- If neither candidate passes, the README states "measured, not adopted" with numbers — still a
  strong interview answer (ADR-0003 §3.1).

## Sources (checked 2026-09-24)

TypeSafe blog "Introducing System One Models & Jev"; MarkTechPost 2026-09-19; Requesty "TypeSafe
Jev explained"; laya.convaiinnovations.com; Flowtivity "Laya: The Open-Source Jev Alternative,
Benchmarked Honestly"; DEV Community "Jev vs Laya".
