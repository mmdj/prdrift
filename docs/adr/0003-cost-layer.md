# ADR-0003 — Cost layer for PRD ↔ Code Drift Detector

**Date:** 2026-09-20 · **Status:** accepted · **Supersedes:** the two proposal docs in `sources/`
(filed as ADR-0003 on 2026-09-24; formerly `Docs/00_DECISION_cost_layer.md`; content unchanged)
· **Amended by:** ADR-0006 (§3.1: Laya added as a candidate, insertion points and extra week-18 criteria)

This file resolves the conflicts between `sources/cost_aware_router_integration - Cloude.md` and
`sources/cost_aware_router_integration - chatGPT.md`. Both proposals stay as source material.
Where they disagree with this file, this file wins.

Method: both docs were analysed from two angles — fastest path to a working prototype, and
what is needed to turn it into something sellable. Conflicts are resolved below with reasons.

---

## 1. The governing rule

> **Record facts early. Defer policies.**

A **fact** happens once and cannot be reconstructed later: this call cost $0.004, took 2.1 s, used
prompt version 3. Not logged at the moment of the call = lost forever.

A **policy** is a rule for choosing something: "security criteria always go to the expensive model".
A policy can be written any time and rewritten freely.

Consequence: columns that record facts go in at week 4 even when useless (one hour of work each).
Fields that encode a product policy that does not exist yet (`latency_sla_ms`, `requested_quality`,
`predicted_cost`) are not written at all. This rule sorts most of the disagreement between the two
proposals.

---

## 2. Direction

Build the detector as a **per-criterion evidence ledger** from the start. Add routing last.

The cheap/expensive switch itself is ~90 lines and one `if`. It is not a subsystem. What takes time
is earning the right to claim it works: a measured baseline (week 4) and an eval set with known
correct answers (weeks 10–11). Without those two, "cheaper at the same quality" is marketing, and an
interviewer takes thirty seconds to find that out.

`PLAN_30_weeks.md` §5 already routes this correctly: measurement from week 4, cascade on week 18.
Neither proposal adds a stage to that path; they argue about detail inside it.

**Hard constraint:** no cost-layer task may touch weeks 10–11. Week 11 is the ⛔ gate — no numbers
means the application wave does not start on week 12, which pushes the job search by a month or more.
With no salary after 02.10.2026 that is money, not schedule.

---

## 3. Resolved conflicts

### 3.1 External triage services (Jev and successors) — decision deferred to week 18

Jev is a closed paid API, public since 15.09.2026, that answers cheap typed questions ("how complex
is this case?"). The chatGPT doc makes it stage 4; the Claude doc rejects it outright. Neither is
adopted: **the decision is deferred, with criteria, to week 18** (10–16.01.2027).

**Why deferring is correct.** The objections are of two kinds and they age differently.

- *Technical* — five days old, trained on synthetic data, no independent calibration curve. This
  expires on its own. By week 18 it is ~4 months old: either independent measurements exist, or it
  quietly died. Nothing to decide today.
- *Commercial* — anything in the hot path sees 100 % of client diffs, so it becomes a named
  subprocessor in the data-processing agreement and in every security questionnaire. This does not
  expire, but it only bites when actually selling to a buyer with a security review. While the
  project is a portfolio piece the objection does not apply, and designing today around a
  hypothetical sale later is the wrong trade.

Week 18 is also the first point where such a service has anywhere to go: no cascade and no eval set
exist before it, so there is nothing to compare against.

**The criterion is not price.** Jev is cheap per call ($0.042/1M input), but triage is a rounding
error in this cost structure either way. The expensive part is the expert tier on complex criteria.
So the question is not "is it cheap" but **"does it decide better what to send to the expensive
model"** — better decisions mean the expert tier fires less often. That is measurable: run the same
eval cases twice, own classifier vs the service, compare expert-tier call count at equal recall on
critical categories. One row in a table that exists anyway.

**Adopt at week 18 only if all four hold:**

1. **Alive and stable** — response schema unchanged over the months, pricing stable, vendor shows
   signs of life.
2. **Independently measured** — third-party numbers exist, or measured on our own eval set. Vendor
   claims are not evidence.
3. **Beats our own classifier on our data** — fewer expert-tier calls at equal recall. Within noise
   means do not adopt: that is paying a middleman for nothing.
4. **Fallback exists** — the rules classifier stays in the code and works when the service is
   unreachable. Not for architectural elegance: an external service in the hot path with no fallback
   means the demo dies exactly when it is being shown.

Any one missing → keep the own classifier and put a line in the README: "measured, not adopted, here
are the numbers". That is a strong interview answer whichever way it goes.

**★ Survey alternatives first, week 17–18.** Do not evaluate Jev against "own classifier" only. This
category moves fast and by January 2027 there will likely be options that do not exist today. Spend
half a day on a survey and compare at least: Jev; own deterministic rules; own embedding classifier
(pgvector is already in the stack from week 7, so this is nearly free); a small local model via Ollama
used purely as a classifier; a cheap hosted small model; and whatever is new by then — including
native routing features shipped by the model providers themselves, which is the most likely place for
this capability to end up. Record the survey in `docs/` with dates and prices, so the README line is
backed by an actual comparison and does not go stale.

**Keep the door open now — one function, not an interface.** The triage call lives in a single
function with a clear signature from the start:

```python
def triage(criterion, diff_facts) -> Tier: ...
```

Rules go inside it first. Swapping in any external service later means changing the body of that one
function and nothing else. This is deliberately **not** the `DecisionRouter` interface with pluggable
adapters from the chatGPT doc: that is an abstraction maintained for a second implementation which
does not exist yet. A single function is not an abstraction, it is ordinary code that would be written
this way regardless. Promote it to a real interface at week 18 only if two implementations actually
ship — that is also when its commercial value ("the decision layer can run inside your perimeter",
a contract line) becomes real.

### 3.2 Quality gate — deterministic only

A quality gate is the check an answer must pass before it is accepted. It must be plain code, never
a second model call.

**Cost.** The cascade's whole point is not paying twice. An LLM gate runs on 100 % of requests while
escalation runs on a small fraction, so it taxes the full volume to save on a slice. Rough numbers:
cheap = 1 unit, expensive = 20, escalation rate 25 %. Cascade = 1 + 0.25 × 20 = 6 against a baseline
of 20. Add an LLM gate costing 3 and it becomes 9 — half the gain eaten by the control instrument.

**Latency.** From the owner's week-2 measurements: granite 3b on CPU produces ~10 tok/s. An LLM gate adds seconds
per request; a deterministic one adds microseconds.

**Reproducibility.** A model grading a model is "checked its own work". Run it twice, get different
decisions, and the week-18 table stops being a measurement.

What the gate actually checks (all deterministic, ~30 lines, week 2–4 material):
- schema valid — free, Pydantic raises by itself;
- the cited file path exists in the diff;
- the cited line number falls inside a changed hunk;
- the finding is one of the allowed types, required fields non-empty;
- **grounding check** — every claim must quote a span of the diff, and the program verifies the quote
  exists. The model must cite; the code verifies the citation. Failure → escalate.

Two items from the chatGPT doc's gate list are misplaced and are moved:
- "claims not present in the code" → becomes the grounding check above;
- "missed critical edge case" → that is **recall**, measured on the eval set, not checkable at runtime.

"Run the tests" from the Claude doc does not apply here — this analyses someone else's PR, with no
environment and no right to execute it.

### 3.3 Granularity — split into three levels

The real disagreement. Resolved by separating three things that were being treated as one:

| Level | Granularity | When | Cost |
|---|---|---|---|
| Data storage | per criterion | week 3 | zero — a `Finding` is already about a criterion |
| Skip untouched criteria | per criterion | weeks 9–10 | ~30 lines, sets and dicts |
| Tier selection | per PR → per criterion | week 18 | see below |

**Skip is the largest saving in the project and it is free.** If no file and no symbol named in a
criterion is touched by the diff, the criterion never reaches a model. No tokens at all. The cheapest
call is the one that did not happen. Rule from the chatGPT doc, kept verbatim: skip only on confident
structural evidence — low confidence means analyse, never silently skip. A silent skip is a false
negative that cannot be traced, and that is the one error class that kills a deal.

**On tier selection**, neither proposal noticed this: a list of critical categories (auth, limits,
default values, Non-Goals) is needed *anyway* for the gate rule "critical criterion → always escalate".
Once that list exists, per-criterion tiering is the same list applied at the entrance instead of the
exit. Write it once, use it at the exit on week 18, flip it to the entrance later. An expensive
redesign becomes a flag.

**Batching (from the commercial analysis, missing in both docs):** N criteria as N calls repeats the
system prompt N times and ends up *more* expensive than per-PR. Correct shape: decide per criterion,
execute in batches per tier — all cheap-tier criteria in one call returning a structured array.

### 3.4 No gateway library — against the Claude doc

The Claude doc says take LiteLLM instead of writing a router. Rejected.

A gateway is a large thing: retries, rate limits, per-team keys, billing, provider health. None of
that is being built. What is being built is `model = MODELS[tier]` — a dict, not a proxy.

Cost of taking it anyway: another service to run and configure, a foreign cost accounting that must
be reconciled with ours (the README numbers must be ours and verified), and a foreign abstraction to
debug at week 6 of learning Python. Also week 4 deliberately puts four providers on one task so the
differences are visible — where `usage` lives, who reports cached tokens. A unifying wrapper hides
exactly that.

Revisit at week 18 only if juggling SDKs actually gets in the way; by then a 40-line own wrapper exists.

### 3.5 Positioning — agreed, but reworded

Both docs forbid turning this into a generic router / LLM gateway. Agreed, and the reason is market,
not just interviews: LiteLLM is free and open, Portkey and Helicone are funded, and model providers
keep absorbing such features. Price in that category trends to zero.

But "cost optimization layer" is still talk about *our* costs, which nobody buys. The noun is
**policy**, not router:

> Analysing a PR costs no more than $X and never drops below Y % recall on critical categories.
> Here is the receipt: which criterion, which model, what it cost, why.

Interview form: "quality is the constraint, cost is the objective, and I can prove the constraint held."

---

## 4. Cut from both proposals

| Cut | Reason |
|---|---|
| Semantic cache (Claude doc) | Needs a second labelled set of "similar but not equivalent" PRs to measure false hit rate. README line instead: considered, rejected, exact cache on commit covers the real case (webhook retry) |
| Jev adapter at stage 4 (chatGPT doc) | Not cut — deferred to a week-18 decision with criteria, after a survey of alternatives. See §3.1 |
| Three tiers cheap/balanced/expert | Two tiers. Balanced adds a dimension to the eval matrix and a line to the $30/month budget, and adds nothing to the story |
| `expected_cost` formula with escalation probability | Needs a calibrated probability that does not exist yet. Measure actual cost |
| Router confidence calibration | Reliability diagrams and Brier score — an ML research task, not applied engineering |
| `AnalysisRequest` with `latency_sla_ms`, `requested_quality`, `max_budget_usd`, `predicted_cost` | Policies of a product with paying clients on different SLAs. Every always-`None` column is an interview question with no good answer |
| `cost_per_critical_finding`, false cache hit rate, reasoning tokens | Each needs another labelling layer or a model tier not in the budget |
| YAML tier config | One dict in `config.py` |
| Fourth eval run `router_without_gate` | Not cut — made free, see §6 |
| LangGraph as the cascade implementation | The cascade stays a function, so week 18 does not depend on weeks 14–15 |
| Second workload (`workResearcherAI`) | A second 60 %-done project is weaker than one finished one |
| Enterprise architecture, route explanation UI | Zero code. Keep as text in `scaling_notes.md`, learn it, say it in interviews |

---

## 5. Schedule (mapped onto PLAN_30_weeks; ★ = not already in the plan)

| Week | Work |
|---|---|
| 4 | Baseline: same 5 cases on Ollama / Groq / Anthropic — tokens, $, seconds. ★`log_run()` writing one JSONL line per call. Money counted **only** for Anthropic; Ollama and Groq are free, so "savings" there would be fiction |
| 6 | Exact cache; `max_tokens`; short output format; stable prompt prefix. ★Webhook idempotency key — the plan puts it at week 16, but the webhook appears at week 6, leaving ten weeks of double comments and double billing |
| 9–10 | Diff noise filter (lock files, generated code, whitespace); RAG over functions instead of whole files; ★structural skip of untouched criteria |
| 10–11 | ⛔ Eval set — **24 cases, not 40**, ★generated by script; negative control = same PRD with zero injections. `$` column in the report |
| 12 | 📌 README v1 with the Cost section and the first numbers. Public repo. No cascade yet — "I measured cost and quality, cascade is next" is an honest and sufficient story |
| 16 | Budget cap per PR and per repository; max N escalations |
| 17 | Langfuse — cost visible per step. ★Half a day: survey triage options as they stand then (§3.1), write it up in `notes/` |
| 18 | **Cascade**: cheap → deterministic gate → expert. ★Triage decision against the four criteria of §3.1. Pareto chart and table in README |
| 23 / 27 | "cost: $0.0X, tier: cheap" line in the PR comment; cost column in the dashboard |
| 30 | Buffer: extend eval set to 40 if time remains |

**Biggest time trap, and it is in MASTER, not in these proposals.** Building 40 eval cases by hand is
20–40 hours and does not fit weeks 10–11. Fix: 24 cases (the difference is invisible on the chart and
nobody asks at interview), generated by script — injections are programmatic mutations (change a
constant, delete a branch, add an extra function) so ground truth comes for free.

**Second trap.** The plan puts "PostgreSQL + pgvector in Docker" at week 7 but teaches Docker at
week 19 — a twelve-week gap, on Windows. Week 7 uses exactly one `docker run` with the ready
`pgvector/pgvector` image, a named volume, no compose, no learning Docker.

**Third trap.** Anthropic prompt caching has a minimum cacheable prefix (~1k tokens). A short system
prompt simply will not cache and `cache_read_input_tokens` stays zero — know this before week 18 or
lose a day hunting a non-existent bug.

---

## 6. Free win — the fourth eval mode

`router_without_gate` needs no separate run. The cascade run already logs the cheap tier's answer
*before* escalation; compute metrics over those answers and the mode falls out for free. That gives
the strongest chart in the README from a single run: three points — cheap and bad, expensive and good,
cheap and almost as good because of the gate.

Budget check: 24 cases × 3 modes = 72 calls per run, and `always_cheap` runs free on Ollama. The
chatGPT doc's full matrix (40 × ~5 criteria × 4 modes = 800 calls per run, ten runs) exceeds the
$30/month limit several times over.

---

## 7. Write into the schema now (~2–3 days spread over weeks 4–18)

Almost all of this is columns, not systems. Useless today, unrecoverable later.

1. **Accounting wrapper on every LLM call** — tenant, model, tier, in/out/cached tokens, $, ms,
   `prompt_version`, `model_version`, input hash, `escalated`. **Week 4, not week 16** — otherwise
   30 call sites get rewritten and the first twelve weeks of cost history are lost, which is exactly
   the data that makes the best interview chart.
2. **`tenant_id` in every table and in the cache key**, together with `prompt_version`,
   `model_version`, routing-policy version and the criteria set. Retrofitting tenant into the cache
   key is not technical debt — it is a window in which the cache could serve one company the analysis
   of another company's code. One cross-tenant leak ends a dev-tools product.
3. **Prompts live in versioned files**, not in f-strings inside functions. Without this the week-18
   table is not reproducible and the main interview artifact collapses on the first follow-up question.
4. **Separate raw input from derived data.** Persist derived by default — hashes,
   `repo/commit_sha/file_path/line_range`, findings, metrics. Raw diff stays in memory or in a TTL
   table behind a per-tenant `retain_diff` flag, off by default. Own eval repos turn it on. Nothing
   already stored can be un-stored.
5. **Append-only `analysis_run`** as the audit record — INSERT only, never UPDATE. External
   observability (Langfuse, Datadog) receives metadata and metrics; prompt bodies only behind a flag,
   because a trace containing client code makes the tracing vendor another subprocessor.
6. **`allowed_providers` and region are router *inputs*, not a post-filter.** Residency contradicts
   cost optimisation: the cheapest model may not be available in the required region. A router that
   "finds the cheapest" is replaced wholesale by one that "finds the cheapest among the allowed".
   The Claude doc files this under optional reference design; commercially it is the mandatory part
   and the Pareto chart is the optional one.
7. **`tenant_llm_credentials` field (BYOK — bring your own key), no UI.** One field keeps the option
   open. It alone answers data residency, shortens the subprocessor list, and turns the cost layer
   from margin into a headline: "70 % cheaper PR analysis on your own key". Price of that path:
   no markup on tokens, pure per-seat or per-repo pricing. Do not choose now — just keep it possible.
8. **Acceptance signals from the first PR comment**: reaction, thread resolve, a later commit touching
   the cited lines. These events cannot be reconstructed afterwards. **Finding acceptance rate** is
   the only quality metric that survives contact with a real client — the eval set measures agreement
   with our own labels, acceptance measures usefulness. Best number for the week-23 landing page.
9. **"PR content never controls tool calls"** — from the first tool call at week 13, not from week 17.
   Diff and PR description are untrusted input that the agent reads before writing comments and
   creating subtasks. Also a good interview story that other candidates will not have.
10. **Eval data only from own repos and Kubernetes KEPs** (public, Apache-2.0, Goals / Non-Goals /
    Test Plan structure maps onto the drift categories). Nothing from Ilyon — including tickets,
    requirement wording, internal process descriptions and system names, not only code. The IP clause
    does not expire on 02.10.2026.

---

## 8. Metrics, sorted by who cares

- **Sells to the client:** recall on critical drift; **false-positive rate / noise per PR** (the churn
  metric in this category — teams switch AI reviewers off because of noise, not misses; both proposals
  file it as an engineering number, which is the wrong rank); cost per PR; p95 latency **relative to
  the moment of merge** — "the comment arrives before a human starts reviewing, 95 % of the time",
  not an abstract number.
- **Margin (pricing, not sales):** cost per PR analysed, cost per accepted finding.
- **Engineering only:** escalation rate, cache hit rate, share of traffic on the cheap tier, Pareto
  cost-vs-quality. All internal — and the Pareto chart is still one of the best portfolio artifacts
  in either proposal.
- **Cannot be measured in a portfolio project:** reduction in defects leaking to QA/production. Needs
  design partners and six months. Say so honestly.

---

## 9. Unit economics — why this layer exists at all

Competitors price around $20–30 per developer per month; the market will not allow much more. A
30-developer team is $700–900/month of revenue and produces 200–400 PRs. Full frontier-model analysis
with RAG context runs $1–4 per PR. Cost of goods $200–1600 against revenue $700–900.

**Naively implemented, the product is unprofitable.** So the cost layer is not decoration and not a
"second pillar" — it is a precondition of the business model. That is also the correct answer to
"why routing": not "to be cheaper", but "otherwise per-seat pricing in this category does not close".

⚠️ These figures come from the analysis, not from independent verification. Competitor pricing and
capabilities are already scheduled for checking at week 12 — treat as hypothesis until then.

---

## 10. Product note — the buyer in `product_notes.md` is wrong

`product_notes.md` names "teams of 10–100 developers" as the buyer. That is a description of
CodeRabbit's market, and it is taken. Such a team installs a ready product in 15 minutes.

Not taken: places where a requirement/code mismatch produces a **mandatory document for an auditor** —
medtech (IEC 62304, FDA), automotive and avionics (ISO 26262, DO-178C), regulated fintech, and EU AI
Act high-risk systems. That buyer pays for **evidence**, not detection: "prove to the auditor that
REQ-114 was verified in commit abc123". Jama, Polarion and Codebeamer live there but work at document
level and never look at the code — they trust the human who ticked the box. That gap is real.

Three defensible things, in descending order: the traceability artifact; a recall contract on critical
categories; data isolation as a feature (BYOK, per-tenant provider allowlist, zero-egress mode).
Not defensible: better prompts, smarter RAG, cheaper — all reproducible in a week by a team of forty.

Honest verdict: weak as a business, strong as an asset for getting hired. `PLAN_30_weeks.md` §7 already
ranks the product second after the offer — do not revisit that.

⚠️ Same caveat as §9: competitor capabilities and market segments are unverified. Check at week 12.
