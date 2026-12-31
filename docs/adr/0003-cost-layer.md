# ADR-0003 — Cost layer: record facts early, route by policy late

**Date:** 2026-09-20 · **Status:** accepted ·
**Amended by:** ADR-0006 (§3.1: Laya added as a candidate, insertion points and extra criteria),
ADR-0028 (milestones: the structural skip and the cascade come at M7, the budget per PR at M6) ·
**Edited:** 2026-12-31 (wording and milestones; no decision changed)

Two proposals for a cost layer were compared: one builds on a ready gateway library (LiteLLM), the other
on its own router with three tiers and an outside triage service. This file keeps what both agree on and
resolves the conflicts, with reasons.

---

## 1. The governing rule

> **Record facts early. Defer policies.**

A **fact** happens once and cannot be reconstructed later: this call cost $0.004, took 2.1 s, used
prompt version 3. Not logged at the moment of the call = lost forever.

A **policy** is a rule for choosing something: "security criteria always go to the expensive model".
A policy can be written any time and rewritten freely.

Consequence: columns that record facts go in with the first LLM calls (M1), even when nothing reads them
yet. Fields that encode a product policy that does not exist yet (`latency_sla_ms`, `requested_quality`,
`predicted_cost`) are not written at all.

---

## 2. Direction

Build the detector as a **per-criterion evidence ledger** from the start. Add routing last.

The cheap/expensive switch itself is about 90 lines and one `if`. It is not a subsystem. What takes time
is earning the right to claim it works: a measured baseline (M1) and an eval set with known correct
answers (M3). Without those two, "cheaper at the same quality" is marketing.

**Hard constraint:** cost work never delays the first eval report. No numbers, no routing.

---

## 3. Resolved conflicts

### 3.1 External triage services (Jev and successors) — decided with the cascade

Jev is a closed paid API, public since 15.09.2026, that answers cheap typed questions ("how complex
is this case?"). **The decision is deferred, with criteria, until the cascade is built.**

**Why deferring is correct.** The objections are of two kinds and they age differently.

- *Technical* — the service is days old, trained on synthetic data, with no independent calibration
  curve. This expires on its own: in a few months either independent measurements exist or they do not.
- *Commercial* — anything in the hot path sees 100 % of client diffs, so it becomes a named subprocessor
  in the data-processing agreement and in every security questionnaire. This does not expire, but it
  matters only with a customer who has a security review, so it is no reason to decide today.

The cascade is also the first point where such a service has anywhere to go: without a cascade and an
eval set there is nothing to compare against.

**The criterion is not price.** Jev is cheap per call ($0.042/1M input), but triage is a rounding
error in this cost structure either way. The expensive part is the expert tier on complex criteria.
So the question is **"does it decide better what to send to the expensive model"**: better decisions
mean the expert tier fires less often. That is measurable: run the same eval cases twice, own classifier
vs the service, and compare the number of expert-tier calls at equal recall on critical categories.

**Adopt only if all four hold:**

1. **Alive and stable** — response schema unchanged over the months, pricing stable, vendor shows
   signs of life.
2. **Independently measured** — third-party numbers exist, or measured on our own eval set. Vendor
   claims are not evidence.
3. **Beats our own classifier on our data** — fewer expert-tier calls at equal recall. Within noise
   means do not adopt.
4. **Fallback exists** — the rules classifier stays in the code and works when the service is
   unreachable. An external service in the hot path with no fallback stops every check when it is down.

Any one missing → keep the own classifier and publish the numbers: "measured, not adopted".

**Survey alternatives first.** This category moves fast. Compare at least: Jev; own deterministic rules;
own embedding classifier; a small local model via Ollama used purely as a classifier; a cheap hosted
small model; and whatever is new by then, including native routing features of the model providers.
Record the survey in `docs/` with dates and prices.

**Keep the door open now — one function, not an interface.** The triage call lives in a single
function with a clear signature:

```python
def triage(criterion, diff_facts) -> Tier: ...
```

Rules go inside it first. Swapping in an external service later means changing the body of that one
function and nothing else. This is deliberately **not** an interface with pluggable adapters: that is an
abstraction maintained for a second implementation which does not exist yet. Promote it to a real
interface only if two implementations actually ship.

### 3.2 Quality gate — deterministic only

A quality gate is the check an answer must pass before it is accepted. It must be plain code, never
a second model call.

**Cost.** The cascade's whole point is not paying twice. An LLM gate runs on 100 % of requests while
escalation runs on a small fraction, so it taxes the full volume to save on a slice. Rough numbers:
cheap = 1 unit, expensive = 20, escalation rate 25 %. Cascade = 1 + 0.25 × 20 = 6 against a baseline
of 20. Add an LLM gate costing 3 and it becomes 9 — half the gain eaten by the control instrument.

**Latency.** A small local model on a CPU produced about 10 tokens a second in our first measurement. An
LLM gate adds seconds per request; a deterministic one adds microseconds.

**Reproducibility.** A model grading a model gives different decisions on two runs, and the comparison of
the tiers stops being a measurement.

What the gate checks (all deterministic):
- schema valid — free, Pydantic raises by itself;
- the cited file path exists in the diff;
- the cited line number falls inside a changed hunk;
- the finding is one of the allowed types, required fields non-empty;
- **grounding check** — every claim must quote a span of the diff, and the program verifies the quote
  exists. The model must cite; the code verifies the citation. Failure → escalate.

Two related checks have another place:
- "claims not present in the code" is the grounding check above;
- "missed critical edge case" is **recall**, measured on the eval set, not checkable at runtime.

"Run the tests" does not apply here: this analyses someone else's PR, with no environment and no right
to execute it.

### 3.3 Granularity — split into three levels

| Level | Granularity | When | Cost |
|---|---|---|---|
| Data storage | per criterion | M1 | zero — a `Finding` is already about a criterion |
| Skip untouched criteria | per criterion | M7 | ~30 lines, sets and dicts |
| Tier selection | per PR → per criterion | M7 | see below |

**Skip is the largest saving and it is free.** If no file and no symbol named in a criterion is touched
by the diff, the criterion never reaches a model. No tokens at all. Rule: skip only on confident
structural evidence — low confidence means analyse, never silently skip. A silent skip is a false
negative that cannot be traced.

**On tier selection:** a list of critical categories (auth, limits, default values, Non-Goals) is needed
*anyway* for the gate rule "critical criterion → always escalate". Once that list exists, per-criterion
tiering is the same list applied at the entrance instead of the exit. Write it once, use it at the exit
first, flip it to the entrance later. An expensive redesign becomes a flag.

**Batching:** N criteria as N calls repeats the system prompt N times and ends up *more* expensive than
per-PR. Correct shape: decide per criterion, execute in batches per tier — all cheap-tier criteria in one
call returning a structured array.

### 3.4 No gateway library

Taking LiteLLM instead of writing a router was considered and rejected.

A gateway is a large thing: retries, rate limits, per-team keys, billing, provider health. None of
that is being built. What is being built is `model = MODELS[tier]` — a dict, not a proxy.

Cost of taking it anyway: another service to run and configure, a foreign cost accounting that must
be reconciled with ours (the published numbers must be ours and verified), and a foreign abstraction to
debug. A unifying wrapper also hides the differences between providers that we need to see: where `usage`
lives, who reports cached tokens.

Revisit with the cascade, only if juggling SDKs actually gets in the way.

### 3.5 Positioning — a policy, not a router

This does not turn into a generic router or LLM gateway: LiteLLM is free and open, Portkey and Helicone
exist, and model providers keep absorbing such features. What a customer needs is a **policy**:

> Analysing a PR costs no more than $X and never drops below Y % recall on critical categories.
> Here is the receipt: which criterion, which model, what it cost, why.

Quality is the constraint, cost is the objective, and the evals show that the constraint held.

---

## 4. Considered and cut

| Cut | Reason |
|---|---|
| Semantic cache | Needs a second labelled set of "similar but not equivalent" PRs to measure the false hit rate. The exact cache covers the real case (a webhook retry) |
| Jev adapter in the first version | Not cut — deferred with criteria, after a survey of alternatives. See §3.1 |
| Three tiers cheap/balanced/expert | Two tiers. Balanced adds a dimension to the eval matrix and a line to the $30/month budget |
| `expected_cost` formula with escalation probability | Needs a calibrated probability that does not exist yet. Measure actual cost |
| Router confidence calibration | Reliability diagrams and Brier score — a research task, not needed for the product |
| `AnalysisRequest` with `latency_sla_ms`, `requested_quality`, `max_budget_usd`, `predicted_cost` | Policies of a product with clients on different SLAs. Until those exist, every column would always be `None` |
| `cost_per_critical_finding`, false cache hit rate, reasoning tokens | Each needs another labelling layer or a model tier not in the budget |
| YAML tier config | One dict in `config.py` |
| Fourth eval run `router_without_gate` | Not cut — made free, see §6 |
| LangGraph as the cascade implementation | The cascade stays a function, so it does not depend on the agent |
| Route explanation UI | No code until a user asks for it |

---

## 5. Order of work

| Milestone | Work |
|---|---|
| M1 | Baseline: the same cases on Ollama / Groq / Anthropic — tokens, $, seconds. One ledger line per call. Money counted **only** for paid providers; "savings" on a free one would be fiction |
| M2 | Exact cache; `max_tokens`; short output format; stable prompt prefix. Webhook idempotency key together with the webhook, so a repeated delivery is never billed or commented twice |
| M3 | Diff noise filter (lock files, generated code, whitespace); RAG over functions instead of whole files; eval set generated by script, with a negative control and a `$` column in the report |
| M6 | Budget cap per PR and per repository; max N escalations; tracing with the cost of each step |
| M7 | Structural skip of untouched criteria; survey of triage options (§3.1); **cascade**: cheap → deterministic gate → expert, with a cost-vs-quality chart; the cost and the tier shown in the PR comment |
| M8 | If time remains, the eval set grows from 24 to 40 cases |
| Later | A cost column in the dashboard |

**The eval set is generated, not hand-written.** Building 40 cases by hand takes 20–40 hours. Injections
are programmatic mutations (change a constant, delete a branch, add an extra function), so the ground
truth comes for free; 24 cases, not 40, because the difference would not be visible in the comparison.

**Prompt caching has a minimum prefix.** Anthropic caches only prefixes of about 1k tokens or more. A
short system prompt will not cache and `cache_read_input_tokens` stays zero.

---

## 6. Free win — the fourth eval mode

`router_without_gate` needs no separate run. The cascade run already logs the cheap tier's answer
*before* escalation; compute metrics over those answers and the mode falls out for free. That gives
three points from a single run: cheap and bad, expensive and good, cheap and almost as good because of
the gate.

Budget check: 24 cases × 3 modes = 72 calls per run, and `always_cheap` runs free on Ollama. A full
matrix (40 × ~5 criteria × 4 modes = 800 calls per run, ten runs) exceeds the $30/month limit several
times over.

---

## 7. Write into the schema now

Almost all of this is columns, not systems. Not read today, unrecoverable later.

1. **Accounting wrapper on every LLM call** — tenant, model, tier, in/out/cached tokens, $, ms,
   `prompt_version`, `model_version`, input hash, `escalated`. **From the first milestone**: later every
   call site would be rewritten, and the first cost history would be lost.
2. **`tenant_id` in every table and in the cache key**, together with `prompt_version`,
   `model_version`, routing-policy version and the criteria set. Retrofitting tenant into the cache
   key is not technical debt — it is a window in which the cache could serve one company the analysis
   of another company's code.
3. **Prompts live in versioned files**, not in f-strings inside functions. Without this no comparison of
   prompts or tiers is reproducible.
4. **Separate raw input from derived data.** Persist derived by default — hashes,
   `repo/commit_sha/file_path/line_range`, findings, metrics. Raw diff stays in memory or in a TTL
   table behind a per-tenant `retain_diff` flag, off by default. Our own eval repositories turn it on.
   Nothing already stored can be un-stored.
5. **Append-only `analysis_run`** as the audit record — INSERT only, never UPDATE. External
   observability receives metadata and metrics; prompt bodies only behind a flag, because a trace
   containing client code makes the tracing vendor another subprocessor.
6. **`allowed_providers` and region are router *inputs*, not a post-filter.** Residency contradicts
   cost optimisation: the cheapest model may not be available in the required region. The router finds
   the cheapest **among the allowed**.
7. **`tenant_llm_credentials` field (BYOK — bring your own key), no UI.** One field keeps the option
   open. It answers data residency and shortens the subprocessor list.
8. **Acceptance signals from the first PR comment**: reaction, thread resolve, a later commit touching
   the cited lines. These events cannot be reconstructed afterwards. **Finding acceptance rate**
   measures usefulness, while the eval set measures agreement with our own labels.
9. **"PR content never controls tool calls"** — from the first tool call. Diff and PR description are
   untrusted input that the agent reads before writing comments and creating subtasks.
10. **Eval data only from our own repositories and Kubernetes KEPs** (public, Apache-2.0; Goals /
    Non-Goals / Test Plan map onto the drift categories); PRD §12 adds Python PEPs later. Nothing that belongs to a client or
    another company: no code, tickets, requirement wording, process descriptions or system names.

---

## 8. Metrics, sorted by who needs them

- **The customer:** recall on critical drift; **false-positive rate / noise per PR** (teams switch AI
  reviewers off because of noise, not misses); cost per PR; p95 latency **relative to the moment of
  merge** — "the comment arrives before a human starts reviewing, 95 % of the time", not an abstract
  number.
- **Pricing:** cost per PR analysed, cost per accepted finding.
- **Engineering only:** escalation rate, cache hit rate, share of traffic on the cheap tier, Pareto
  cost-vs-quality.
- **Not measurable yet:** reduction in defects leaking to QA or production. That needs design partners
  and six months.

---

## 9. Why this layer exists at all

A full analysis with a frontier model and RAG context costs an estimated $1–4 per PR. At a few hundred
PRs a month per team that is too much for a tool that runs on every pull request. So the cost layer is
part of the design from the start, not an optimisation added later.

These figures are estimates made before the first measurements; the measured price per PR is in
`evals/reports/`.

---

## 10. Product note — who needs the evidence

A requirement/code mismatch matters most where it produces a **mandatory document for an auditor**:
medtech (IEC 62304, FDA), automotive and avionics (ISO 26262, DO-178C), regulated fintech, and EU AI Act
high-risk systems. There the need is **evidence**, not only detection: "prove to the auditor that REQ-114
was verified in commit abc123". Requirement management tools such as Jama, Polarion and Codebeamer work at
document level and rely on the person who ticks the box.

What follows for the design, in order: the traceability artifact; a promised level of recall on critical
categories, written into the contract; data isolation as a feature (BYOK, per-tenant provider allowlist,
zero-egress mode). Better prompts or a smarter search alone are not a lasting advantage.

The statements about other tools and markets are hypotheses, not verified facts.
