# PRD — PRDrift (PRD ↔ PR drift checker)

<!-- doc-sync: canonical=EN version=2.23.7 -->

| Field | Value |
|---|---|
| **Version** | 2.23.7 |
| **Status** | Draft — pending owner review |
| **Owner (PM)** | Michael Dolzhansky |
| **Last updated** | 2027-01-01 |
| **Canonical language** | English. Russian copy: [`PRD.ru.md`](PRD.ru.md) — must carry the same version |
| **Related** | [`ARCHITECTURE.md`](ARCHITECTURE.md) · [`adr/`](adr/) |

> Naming: in this document **"PRD"** alone means *this* document. The client's requirement
> documents that the product analyses are called **source PRDs**. The product name **PRDrift**
> reads as "PR drift" and contains "PRD" + "rift" (ADR-0009; formerly "Drift Detector").

---

## 1. Summary

A feature is described in a **source PRD** (a Word document or a Google Doc, usually with review
comments) and discussed in a task tracker (Jira, Asana), often partly in Hebrew. Code for the
feature arrives as one or more pull requests.

PRDrift turns the source PRD into a list of atomic, testable **requirements** with stable
IDs (`REQ-001`) and quotes pointing back to the original, lets a human approve that list once per
document version, and then checks every PR of the feature against it: what is implemented, what
contradicts the requirement, what is missing, what the code does that nobody asked for.

The approved list is also the feature's **living requirements checklist**: a readable, annotated
view of a dense document that the product manager, the team and their AI coding agents work from,
kept honest against the real code — a tick counts only when a PR check backs it with evidence.

Where sources disagree — the PRD, the tracker comments and the code — it does not guess: it **asks
the product manager**, with quotes and links, and records the decision. Each decision turns into
an action: a subtask for the developer, a deferral to a later phase, waiting for clarification, or
(Later, F-29) a marked AI edit to the source PRD. In parallel it produces **manual test cases** linked to
requirement IDs for the QA team. Generated automated tests are outside the prototype (F-31, Later).

Scope stays at **one source PRD versus one PR at a time**; coverage accumulates across the PRs of
a feature. Quality and cost are measured on an eval set and published.

---

## 2. Problem and context

- **Specification drift.** Requirements, discussions and code diverge silently: a limit is
  dropped, a decision made in a comment never reaches the document, a feature appears that nobody
  asked for. Reviewers check code quality; few check the code against the document line by line.
- **Requirements live in messy places.** In practice they are Word files and Google Docs with
  comment threads, plus task comments in several languages — rarely a clean list of acceptance
  criteria.
- **AI-generated code amplifies drift.** Assistants follow the prompt, not the document.
- **Regulation makes traceability mandatory.** EU AI Act (relevant obligations in force since
  2 August 2026), IEC 62304 (medical software), ISO 26262 / DO-178C (automotive, avionics) require
  evidence that each requirement was implemented and verified. Existing tools (Jama, Polarion,
  Codebeamer) link documents to commits and trust the human who ticked the box — they never read
  the code.
- **The gap:** evidence-backed checking of requirement ↔ discussion ↔ code at PR time, with the
  product manager kept in the loop.

**Audience (hypothesis of 2026-12-13).** First of all regulated medtech teams, in Israel and abroad:
PRDrift finds where code does not match a requirement before the audit and the release, with quotes,
as evidence next to the team's ALM (application lifecycle management: the requirements and
traceability tool they already use), not as a new ALM. It is a tool for the company; the auditor does
not demand it. Regulatory (RA) consultancies use it themselves and bring it to their clients. Startups and
other product teams can try it, but they are not the audience the product is built for. To be validated in
conversations with teams (OQ-4).

---

## 3. Goals

| ID | Goal |
|---|---|
| G-1 | Turn a source PRD into an approved list of atomic, grounded requirements with stable IDs |
| G-2 | Detect per-PR drift against that list with **measured** recall and false-positive rate |
| G-3 | Never decide disputed truth silently: surface conflicts to the product manager with evidence and record the decision |
| G-4 | Turn decisions into actions in the team's tools (subtask, deferral; marked PRD edit: Later, F-29) |
| G-5 | Give QA manual test cases linked to requirement IDs (automated tests: Later, F-31) |
| G-6 | Predictable cost: requirements extracted once per document version; cost recorded per call and capped |
| G-7 | Safe with untrusted input and client data: prompt-injection containment, no client code executed on our infrastructure, tenant isolation |
| G-8 | Every README claim backed by an eval report and a cost table |
| G-9 | One living, readable requirements checklist per feature that people and AI coding agents work from, where every tick is backed by code evidence |

## 4. Non-goals

| ID | Non-goal | Why |
|---|---|---|
| NG-1 | Repository-wide requirement ↔ code analysis | Greptile / Augment territory; one source PRD vs one PR is the unit |
| NG-2 | Cloning client repositories | Only the PR diff and specific files via API |
| NG-3 | Executing client code on our infrastructure | Security (a PR can carry malicious code → remote code execution with our secrets and other tenants' data), per-repo environments, and buyer security reviews. Generated tests, when built (Later, F-31), run only in the client's environment (ADR-0005) |
| NG-4 | PDF as a source PRD | Loses document structure; excluded by owner decision 2026-09-24 |
| NG-5 | Silent edits to source documents or tracker items | Every write is marked as AI-made and needs human approval or is a draft |
| NG-6 | Blocking merges | Advisory tool |
| NG-7 | A generic LLM router / gateway; fine-tuning or hosting own models | Not the product; ADR-0003 §3.5 |
| NG-8 | Open Chinese models as the default model that checks a pull request, or as the model that answers in a public demo. A public comparison of models may show their eval numbers. The free code search is an exception: it uses Qwen3 on Cloudflare, which only finds code and decides nothing; the paid mode uses Voyage (ADR-0025) | Objections of buyers and auditors |
| NG-9 | In the prototype: Confluence/Notion sources, generated automated tests, mutation testing at scale | Owner decision 2026-09-24 — product vision, not prototype (§11 "Later") |

---

## 5. Users and personas

| Persona | Context | Job to be done | What they see |
|---|---|---|---|
| **P-1 Product manager** (decision owner) | Writes the source PRD; answers questions in comments; decides what is true | "Show me where code, document and discussion disagree, with quotes, and let me decide in one click" | Clarification requests in the tracker and dashboard; proposed PRD edits |
| **P-2 Head of QA / RA and engineering lead** (hypothesis: regulated medtech, §2) | Own delivery and the audit evidence that each requirement is implemented and verified | "Show me where code does not match a requirement before the audit and the release, with quotes, as evidence next to our ALM" | Dashboard, reports, coverage, evidence export (F-40) |
| **P-3 Developer / PR author** | Wants fast, quiet feedback | "Show me what I missed and nothing else; give me a clear subtask if something must change" | PR comment, subtasks, optional generated tests |
| **P-4 QA lead / tester** | Writes and runs test cases | "Give me test cases per requirement, importable into our tool" | Manual test cases (tracker, CSV), autotest reports |
| **P-5 Technical evaluator** (a team that considers PRDrift) | Reads the repository before a trial | "Does it work, how do you know, what does it cost?" | README, eval and cost tables, demo |

---

## 6. User stories

| ID | Story | Acceptance criteria |
|---|---|---|
| US-1 | As P-1, when I link a source PRD to a feature, I get a numbered list of requirements, each with a quote and a link to its place in my document, and I approve or edit it once | Every requirement quotes the source verbatim; ambiguous passages are flagged; nothing is checked against an unapproved list |
| US-2 | As P-3, when my PR is checked, I see per requirement: done, contradicted, missing, not verified, not in this PR, deferred, needs decision; plus behaviour I added that is not in the PRD | One visible PR comment (F-14); each item cites PRD quote and diff lines |
| US-3 | As P-1, when the PRD, a tracker comment and the code disagree, I get a question with all quotes and links and a set of answers | Posted as a tracker comment mentioning me (M7) and shown on the browser page (M5); my answer is stored and reused |
| US-4 | As P-1, I choose per issue: fix the code, change the PRD, wait, or move to phase N | "Fix" opens a developer subtask with the exact change; "change PRD" writes an AI-marked edit to the original (Later, F-29); "phase N" labels the requirement; "wait" blocks the item |
| US-5 | As P-1, when I change my document, the product notices and shows which requirements were added, changed or removed, and which PRs need re-checking | No full re-extraction without a document change; diff is per requirement, not per line |
| US-6 | As P-4, I get manual test cases per requirement and export them to TestRail/Qase or the tracker | Steps, data, expected result, `REQ-ID` on every case |
| US-7 | *(Later, F-31)* As P-3, I can request generated automated tests for my PR, run them in my environment without committing them, and get a pass/fail report per requirement | Files appear only in `tests/drift_generated/`; nothing is committed by the product; failed tests are marked "needs triage", not "bug" |
| US-8 | As P-2, I see a feature's status colour-coded and export a report of what to fix / finish / defer / discuss | Report per feature and per PR; Markdown and CSV |
| US-9 | As P-3, I can re-run a check with `/drift check` in the PR (a dashboard button is Later, F-12) | Same result is served from cache if nothing changed |
| US-10 | As P-1, P-2 or P-3, instead of re-reading a dense source PRD I open one readable checklist of the feature's requirements, and my AI coding agent reads the same checklist before writing code | Each item: `REQ-ID`, plain-language line, verbatim quote with a link to the original, flags, phase, current status with evidence (PR, lines), open questions and decisions. A manual tick without code evidence shows as "claimed, unverified"; a tick contradicted by a later check is flagged. Regenerated after every check or decision; never hand-edited as the source of truth |

---

## 7. Features and scope

Phase = a group of features: **1** core, **2** product-manager process, **3** product, **L** later (not
in the prototype). Phases do not set the order of work: a milestone may take a thin slice of several
phases (ADR-0028). Milestones M0–M8 are defined in §11.

### 7.1 Phase 1 — Core

| ID | Feature | Milestone | Description and acceptance criteria |
|---|---|---|---|
| F-01 | Source PRD ingestion (docx, Markdown) | M1 | A `.docx` is converted automatically into a **canonical Markdown snapshot** with anchors (heading/paragraph ids) back to the original and its review comments stored alongside. Markdown input is accepted as-is (tests, evals). Humans never edit the snapshot |
| F-02 | Change detection and one-way sync | M1 → M2 | Each snapshot has a content hash (plus source revision id when available). Re-conversion and re-extraction happen only when the original changes; otherwise all work uses the stored snapshot and requirement list. Sync is one-way: original → snapshot |
| F-03 | Requirement extraction | M1 | Atomic, testable requirements: `REQ-ID` (assigned by our code as a plain counter, never reused or renumbered; the model returns no ID; the same requirement is recognised across runs by a hash of its normalised quote, and two requirements of one sentence by their text — ADR-0014; carrying IDs over between versions of a document needs the database storage, `PRDRIFT_STORAGE=postgres`: the file storage of local runs numbers every version from `REQ-001`), text, verbatim source quote + anchor, category, `critical` flag, `ambiguous` flag with reason, phase (default 1). **Categories v1:** `functional` (behaviour, logic), `limit` (numbers, bounds, default values), `security` (access, auth), `data` (fields, formats, storage), `ui` (texts, screens; often invisible in a backend diff), `other` (safety valve, so nothing is forced into a wrong category). `limit` and `security` match the critical categories of ADR-0003; clients choose theirs in `.prdrift.yml` (F-13). `performance` is left out on purpose (rarely verifiable from a diff → `other`); a Non-Goal is a kind of requirement, not a category. Review with the evals: if `other` > ~15–20 % of requirements or category agreement (model vs hand labels) is low, revise the list |
| F-04 | Requirement approval | M2 → M5 | A human decides on each extracted requirement, not on a whole version (ADR-0018): accept it, or mark it "not a requirement" with an optional reason (`/drift approve {name} [REQ-...]` and `/drift reject {name} REQ-... {reason}` PR comments or `prdrift approve {name}` CLI at M2; the same two decisions on the Streamlit page at M4; correct the wording and defer to a later phase on that page at M5). A decision stays in force while its PRD sentence is unchanged: what was accepted is never asked again, a new reading of the same sentence by the model or a requirement the model drops does not switch its check off (both are only shown), and only new sentences wait. PR checks use every requirement in force at once; waiting ones are listed in the comment with their PRD sentence and flags, and not checked. A requirement whose quote is not in the PRD word for word is listed apart: it is never checked and cannot be accepted, also one accepted before; it can only be rejected. The one exception is `POST /v1/checks`: it gets no PRD text, so there the caller leaves such requirements out. `prd:` files of a repository are approved the same way. At M2 anyone with access to the repository can decide (roles at M7); the file storage of local runs keeps no decisions, so its checks say that the list is unapproved |
| F-05 | Small-task fallback | M2 | Tasks without a source PRD: requirements extracted from task text, flagged "AI-extracted, not written by a human". Built early for Jira cards written to one template (ADR-0021): only the card's "Done when" section is read, registered as the document `jira:{KEY}` (`prdrift ingest --jira {KEY}` or the PR's branch key); free task text and comments stay with the tracker phase (F-20 – F-22, F-35) |
| F-06 | PR ↔ feature linking | M2 | PR → task via key or URL in title, branch or body; task → source PRD via link; or mapping in `.prdrift.yml`. PR text is written by the PR author (R-17): from M7 a link counts only for a task in the connected tracker, and the PR comment names the task and PRD version used. In the mapping a document is named (registered, F-48) or is a file in the repository. First link built (ADR-0021): a Jira key at the start of the branch name (`DRIFT-41-{slug}`), counted only for the project named in `.prdrift.yml` of the base branch (`jira: {project: DRIFT}`); the PR is then checked against that card only, and the comment names the card and its version |
| F-07 | Diff ingestion | M1 → M3 | Diff from the merge base of the target branch to the PR head (what GitHub shows as "Files changed"); target branch taken from the PR, not assumed `main`. Noise filter (M3, built): lock files, generated output, binaries, serialized scenes and animations, and files with no changed line are dropped; whitespace-only changes are not filtered yet. **Large PRs (ADR-0015, built):** GitHub refuses a one-request diff above ~300 files or ~20 000 lines (`406`); then, and whenever ignored paths (F-13) are set, the diff is assembled from the changed-file list (GitHub lists at most 3000 files): ignored paths and noise are dropped first, then the per-file patches of the remaining files are joined. The comment names the files left unread when a requirement may sit in them (`NOT_VERIFIED`, F-08) or when no file is left to check. A PR whose filtered diff is still over 200 000 characters is checked on retrieved code (F-10) |
| F-08 | Per-requirement status | M1 → M3 | `DONE`, `CONTRADICTED`, `MISSING` (the check did not find it implemented in this PR; the reason says whether the PR changes related code or no code of the PR relates to it; ADR-0024), `NOT_IN_THIS_PR` (set only by a person for one PR, never by the model or the code; ADR-0024), `NOT_VERIFIED` (M3, built: the evidence may sit in files PRDrift did not read — ignored, binaries, scenes and prefabs, sent without a patch, never listed by GitHub, or unreadable at the PR head; the file type decides which requirement categories a file may hold; set only by the code, the reason names those files; never reported as drift, ADR-0015), `DEFERRED(phase N)`, `NEEDS_DECISION`; plus `UNDOCUMENTED_BEHAVIOUR` findings. Feature state accumulates across the feature's merged PRs (ADR-0016): only `DONE` and `CONTRADICTED` from a merged PR change it, inside one PR only its newest run counts, and each `DONE` keeps its evidence (quote and commit sha today; file and symbol are planned) |
| F-09 | Grounding and deterministic quality gate | M1 → M7 | Every claim quotes the source PRD and the diff: each quoted line verbatim, lines in the middle of a code quote may be left out or written as `...`. Code verifies both quotes (`POST /v1/checks` only the diff quote, because it gets no PRD text), and a `DONE` must quote code that is there after the change (built); checks of paths and line ranges and one escalation to a stronger model are planned (M7). Failed → escalate or `NEEDS_DECISION`, never published as fact |
| F-10 | Retrieval over code | M3 | Built (ADR-0025), used when the filtered diff of a PR is over 200 000 characters. The changed files at the PR head are chunked by functions, classes and methods via tree-sitter (ADR-0008; Python, C#, Java, JavaScript, TypeScript, TSX and Go, windows of lines for **any other language**). Each requirement gets one cached search query (its English text plus code keywords from one LLM call, so Hebrew requirements work too) and the 20 nearest chunks (configurable) by dense search, and is then checked in its own LLM call. Embedding model per mode: `Qwen3-Embedding-0.6B` through Cloudflare (free, default) or `voyage-4` (paid, off by default, because the code goes to a new third party). Chunks and vectors live in memory for one run (OQ-11). Measured and rejected: hybrid search with BM25, rerankers. The source PRD is not searched: each requirement carries its verbatim quote (ADR-0023). Undocumented behaviour is not judged for such a PR, and the comment says so |
| F-11 | Structural skip | M7 | Planned, not built yet (moved from M3, ADR-0028). Requirements whose files/symbols the diff does not touch → `MISSING` without an LLM call, reason "no code of this PR relates to it" (ADR-0024); low confidence → analyse |
| F-12 | Triggers | M2; button Later | Automatic on PR opened / ready for review and on pushes (drafts skipped; a debounce for a series of pushes is not built); `/drift check` comment command (M2); dashboard button (Later, with the full dashboard, F-33). Each can be switched off per repository. A `closed` delivery with `merged: true` starts no check; it records that the PR was merged (ADR-0016) |
| F-13 | Repository config file | M2 | `.prdrift.yml`: tracker, source PRD mapping, triggers, ignored paths, budgets, critical categories (the budget and the critical categories are read and validated, but not applied yet). A document entry is either `document:` (a registered name, F-48) or `prd:` (a file in the repository), never both |
| F-14 | PR comment | M2 → M7 | One visible comment per PR: the same result updates it in place (an edit notifies nobody); a changed result moves to a new comment at the bottom of the conversation and the earlier one is minimized as outdated, still readable on a click (ADR-0020); footer with cost and model. PAT on the sandbox repo (M2), GitHub App (M7). `MISSING` items sit in an open section of their own with neutral wording (forgotten or planned for a later PR), not an error and no merge block (OQ-9) |
| F-15 | Cost ledger and exact cache | M1 → M2 | Every LLM call recorded (provider, model, tokens, $, ms, versions), and the embeddings of a run as up to two entries, search queries and code (ADR-0023); cache key includes tenant, snapshot hash, requirement list, diff hash and all versions. Over the size cap (F-10) each requirement's answer is cached on its own |
| F-16 | Eval harness | M3 → M7 | Two levels: requirement extraction (recall/precision of planted requirements, quote validity) and PR drift detection; negative control; prompt-injection cases; Hebrew cases; report with $ and latency. Built: the case format, a generator of mutated cases, the runner over the real extraction and check code, and the report, where every share has its count and exact 90 % interval (a full run is started by hand and its report is committed to `evals/reports/`); recall of the code search can be measured too, but no case has labelled code yet. **Smoke eval gate in CI (M7, planned; until then the evals are started by hand before every change of a prompt, a model or the agent is accepted, ADR-0028):** a fixed subset of about 6 cases runs on every PR that changes `prompts/` or `src/`, on one pinned paid model with a $ cap per run; the merge is blocked when recall or precision falls below the stored baseline minus a tolerance |
| F-17 | Prompt-injection containment | M2 → M7 | Source PRD, comments and PR content are data. From M2 (before the first PR comment): untrusted text is inserted into a prompt in one pass, a closing delimiter tag inside it is neutralised, and an injection regression case (case 6) must pass; the eval set holds case 6 since M3, more injection cases are planned; agent tools are read-only; writes only from deterministic code after human decisions; guardrails layer at M7 |
| F-18 | Demo UI | M4 | Streamlit: upload a docx or paste Markdown + a diff → requirements (approve) → statuses, cost |
| F-45 | Living requirements checklist | M3 → M5; manual ticks Later | Generated from the approved requirement set, latest statuses, decisions and manual ticks (ADR-0010): per item `REQ-ID`, plain-language line, verbatim quote + link to the original, `critical` / `ambiguous` flags, phase, status with evidence, open questions. Markdown via CLI (`prdrift checklist {name}`) and as a collapsed section inside the PR comment (M3, built, database storage only); Streamlit view (M4); read by AI coding agents through MCP `get_requirements_checklist` (M5, F-37); manual ticks in the full dashboard (Later, F-33). A manual tick is "claimed, unverified" until a PR check finds evidence; a contradicting check flags it. Regenerated, never hand-edited. Built items show `REQ-ID`, text, short quote, flags, status, evidence and the PR it came from (an open PR is marked "not merged"); phase, the link to the original, open questions, decisions and manual ticks are planned |
| F-46 | Diagrams in the source PRD (UML: activity, state, sequence, class) | M7; images Later | Each diagram becomes a **figure transcript** stored alongside the snapshot, like review comments: figure id + anchor, method, Mermaid text, a flat list of facts (nodes, labelled edges, notes attached to nodes), model and prompt version when AI-made. Methods by reliability: text diagrams (Mermaid / PlantUML code blocks) parsed deterministically (M7); embedded draw.io / SVG read from their XML and raster images transcribed by a vision model are Later (cut from M6 on 2026-12-13); when built, those transcripts are flagged "AI-transcribed" and cached by image hash, so an unchanged picture is never re-read. Extraction treats a transcript like a section: a requirement quotes a transcript fact and carries the figure anchor; AI-transcribed figures are approved together with the requirement set (F-04). Chunking, wherever the snapshot is cut into sections (F-10 does not search it): a figure is one unsplittable chunk with its heading and caption; a large figure is split by subgraph or swimlane, every chunk keeping the figure id. Eval cases with planted text diagrams (M7). ADR-0011 |
| F-48 | Registered source documents | M2 → M7 | A source PRD usually lives outside the repository, so it is registered with PRDrift once under a name unique per tenant: `prdrift ingest` with a name (M2), Streamlit upload (M4), Drive/Docs link (M7). A new upload under the same name is a new version and needs approval (F-04). The repository keeps only the link: name and `paths` in `.prdrift.yml`. A PR check loads the approved list by name and reads no document; a Jira card (F-05) is the exception, it is read on every check. An unknown name or a document with no approved list → a clear PR comment, no check (ADR-0017) |

### 7.2 Phase 2 — Product-manager process

| ID | Feature | Milestone | Description and acceptance criteria |
|---|---|---|---|
| F-35 | Jira integration (first tracker) | M7 | Read task, subtasks and **comments, including Hebrew**; write comments and subtasks. No tracker port until a second tracker exists (ADR-0026). Reading one card's "Done when" section, read only, is built early (ADR-0021) and is all PRDrift does with Jira until M7 (ADR-0028). Jira comes first because PRDrift's own cards are a live test bed and regulated teams use Jira (owner, 2026-12-13); Asana is Later (F-19, ADR-0026) |
| F-20 | Source-conflict detection | M7 | Detect disagreements between source PRD, tracker comments, earlier decisions and code (e.g. "limit 50" in PRD vs "agreed 100" in a comment) |
| F-21 | Clarification requests | M5 → M7 | M5: the question is shown on the browser page and answered there (F-26). M7, all of it: question to the PM with every conflicting quote, a link to each place (document anchor, comment, code lines) and numbered answer options; posted as a tracker comment mentioning the PM and listed on the browser page. Anti-fatigue: at most 3 questions per PR (the rest batched), one daily digest per PM, questions expire after a set time with a default outcome (`WAIT`). Answers are an option number, a reaction or a button on the page; free-text answers are interpreted and **confirmed back** before any write |
| F-22 | Decision log | M5 | PM answers stored with author, time and evidence; applied automatically in later checks; never asked twice |
| F-23 | Decision actions | M5 → M7 | M5 runs the actions that need no tracker (move to phase N, wait), M7 the rest. Fix code → developer subtask with the exact change and evidence; move to phase N → requirement relabelled and, until the rules of phases are decided (OQ-15), not checked until a person brings it back by hand; wait → item blocked (M5), with a reminder from M7; change the PRD → the PM edits the original and flow A picks up the new version (an AI-marked edit is Later, F-29) |
| F-24 | Source PRD version diff | M7 | On a new document version: requirements added / changed / removed, matched by meaning to keep IDs stable; affected PRs marked for re-check |
| F-25 | Manual test cases | M7 | Per requirement: steps, test data, expected result, `REQ-ID`; export as CSV importable by TestRail and Qase, and as tracker subtasks |
| F-26 | Human-in-the-loop workflow | M5 | LangGraph graph that pauses on `NEEDS_DECISION` and resumes on the PM's answer, given on the browser page; agentic `investigate` step (ReAct, read-only tools, `recursion_limit` 10–15) for uncertain items |
| F-27 | Security, identity and budgets | M2 → M7 | Webhook signature and idempotency, tenant isolation in every query (M2, built); the enforced budget per PR and the minimum security of the public URL: keys in a secret store, an access code and a daily cap for runs that cost money, a billing alarm, the REST API not reachable from outside (M6, ADR-0028); the demo page of M4 has its own rule without an access code (R-9, built); OAuth for Jira and Google, JWT API auth, roles, per-tenant budgets, the full security pass (M7) |
| F-28 | Observability | M6 → M7 | Langfuse traces per LLM step (M6); OpenTelemetry → CloudWatch (M7; Datadog cut on 2026-12-13) |

### 7.3 Phase 3 — Product

| ID | Feature | Milestone | Description and acceptance criteria |
|---|---|---|---|
| F-30 | Google Docs source | M7 | Read text and comment threads; detect changes via revision id / Drive change notifications; same snapshot pipeline as F-01. OAuth scope `drive.file` + Google Picker (the user picks the file; no restricted-scope verification). Testing-mode refresh tokens expire after 7 days — publish the OAuth app before demos |
| F-32 | Model cascade | M7 | Cheap tier → gate → expert tier for failed / uncertain / critical items; two tiers; batched |
| F-33 | Dashboard | M8 if needed; full one Later | Until M8 the Streamlit page (F-18) is the user interface. M8: one React screen with statuses and the decision queue, only if it is needed. Later: the full Next.js dashboard with GitHub login: feature coverage, colour-coded statuses (palette to be agreed), decision queue, approvals, manual ticks, test reports (ADR-0028) |
| F-34 | Reports | M7 | Per feature and per PR: fix / finish / defer / discuss, with evidence links; Markdown and CSV |
| F-40 | Evidence export | M7 | Per feature: requirement → PR → commit → verdict → approver, as CSV and Markdown, built from data already stored; the audit evidence a regulated team keeps next to its ALM (§2). Replaces F-29 in M7 (2026-12-13) |
| F-36 | GitHub App and cloud deployment | M6 → M7 | M6: Docker image, AWS with a public URL of the demo page (ECS Express Mode on Fargate), automatic deploy. M7: queue and worker, installable App (ARCHITECTURE §3) |
| F-37 | MCP | M5 → M7 | Tracker access via MCP where available; own MCP server exposing `check_pr_drift` and `get_requirements_checklist` (F-45) (local M5, AWS M7) |
| F-38 | Acceptance signals | M7 | Reactions, resolved threads, later commits touching cited lines → finding acceptance rate |

### 7.4 Later — product vision, not in the prototype

| ID | Feature |
|---|---|
| F-19 | Asana integration: read task, subtasks and comments, including Hebrew; write comments and subtasks; behind the tracker port. Moved from M5 to Later on 2026-12-13: Jira is the first tracker (F-35, ADR-0026) |
| F-29 | Source PRD write-back, marked AI. docx: tracked changes authored "PRDrift (AI)", accepted or rejected by a human in Word. Google Docs (verified limits, ADR-0007): the API can create neither suggestions nor comments anchored to a passage. So: after the PM approves in the dashboard, a **visible direct edit** via the Docs API, highlighted and labelled "AI edit, approved by <PM>", revertible from version history; fallback: a document-level comment quoting the passage with a heading link. Never a silent edit. Moved from M7 to Later on 2026-12-13; F-40 takes its place |
| F-39 | Confluence and Notion as sources |
| F-41 | Mutation testing of generated tests at scale |
| F-42 | BYOK and provider allowlist UI (schema fields exist from M2) |
| F-43 | Automated tests for non-Python repositories |
| F-44 | Zero-egress mode: decision models (e.g. Laya or Ollama System One, open weights) run inside the client's perimeter (ADR-0006) |
| F-31 | Automated tests on request: generated pytest files in `tests/drift_generated/`, never committed, run only on the developer's machine or in the client's CI, pass/fail report per `REQ-ID` from JUnit XML; a failure means "needs triage" (design kept in ADR-0005). Removed from the prototype by owner decision 2026-09-24 |
| F-47 | Asset change summary for asset-driven repositories (Unity first): a deterministic parser (no LLM) turns serialized asset diffs (`.prefab`, scenes) into a short list — objects added or removed by name, component types, changed script fields with names and values — without transforms, animation curves and internal IDs; images contribute only their added or removed paths, never pixels. Lets requirements implemented only in assets get evidence instead of `NOT_VERIFIED` (ADR-0015). Build only when asset-driven clients appear: almost all of a prefab diff is geometry, curves and internal IDs, not visible text |

---

## 8. Main flows

**A. Source PRD → approved requirements** (once per document version)
1. A source PRD is registered with PRDrift (upload, Drive/Docs link, or a file in the repository mapped in `.prdrift.yml`; ADR-0017).
2. The original is fetched; if its hash / revision is unchanged, stop — everything is reused.
3. Otherwise it is converted to a canonical Markdown snapshot with anchors and stored comments.
4. Requirements are extracted; on a new version they are diffed against the previous version.
5. The PM approves or edits the list; ambiguous passages become clarification requests.
6. The approved list is published as the feature's living checklist (F-45).

**B. PR check** (every trigger)
1. PR → task → source PRD; approved requirement list loaded.
2. Changed files listed; ignored paths and noise dropped; the diff of the remaining files assembled
   from the merge base (ADR-0015); cache checked.
3. Untouched requirements → `MISSING` without an LLM call (ADR-0024; planned, F-11); for a PR over the
   size cap the relevant code is retrieved for each requirement (F-10).
4. Model returns statuses with quotes on both sides; the gate verifies them; uncertain items
   escalate once.
5. Tracker comments and past decisions are checked for conflicts.
6. Run stored; one PR comment updated; conflicts become clarification requests; the living
   checklist is regenerated.

**C. Decision loop**
1. The PM answers a clarification request (on the browser page; a tracker comment from M7).
2. The decision is logged and executed: developer subtask, phase label or blocked item; "change the
   PRD" is done by the PM in the original (an AI-marked edit is Later, F-29).
3. A PRD edit changes the document → flow A detects it → affected PRs are re-checked.

**D. Tests** (parallel, on request)
1. Manual test cases per requirement → CSV / tracker.
2. Generated automated tests — Later (F-31, ADR-0005).

Component view: [`ARCHITECTURE.md`](ARCHITECTURE.md) §3 and §6.

---

## 9. Non-functional requirements

| ID | Category | Requirement | Measured from |
|---|---|---|---|
| NFR-1 | Ingress latency | Webhook acknowledged in < 2 s p99 (GitHub times out at 10 s) | M2 |
| NFR-2 | End-to-end latency | PR comment ≤ 5 min p95 after the PR event | M6 |
| NFR-3 | Cost | Requirements extracted once per document version; median cost per PR check ≤ $0.05 after the cascade; hard cap per PR | Baseline M1, hard cap M6, target M7 |
| NFR-4 | Grounding | 100 % of published statuses and questions carry verified quotes from the source PRD and/or diff | M3 |
| NFR-5 | Human control | 0 writes to source documents or trackers without a human decision, except comments and drafts marked as AI | M7 |
| NFR-6 | Security | No secrets in the repository; webhook signature verified; least-privilege OAuth scopes; OWASP API Top 10 and OWASP Top 10 for LLM Applications reviewed; STRIDE threat model in `docs/THREAT_MODEL.md` (M7); no client code executed on our infrastructure; prompt assembly rules of F-17; before a diff or code goes to an LLM or an embedding provider, files that store secrets are dropped and known secret formats are masked, and the PR comment says so (built at M3) | M2, minimum for the public URL M6, full review M7 |
| NFR-7 | Privacy | Raw diffs not persisted unless `retain_diff`; snapshots stored per tenant; tracing sends metadata only by default | M2 |
| NFR-8 | Isolation | Every row, cache key and query scoped by `tenant_id`; cross-tenant integration test | M2 |
| NFR-9 | Reliability | Retries with backoff, timeouts, dead-letter queue; a failed run publishes no statuses and leaves the last comment as it was. One exception: when the code search of a PR over the size cap fails, the comment says so in one line | M6–M7 |
| NFR-10 | Reproducibility | Versioned prompt files; model, prompt, policy and snapshot versions stored per run; temperature 0 for statuses | M1 |
| NFR-11 | Languages | Source PRDs and comments in English and Hebrew (right-to-left text, mixed-language documents) | M3 |
| NFR-12 | Maintainability | CI on every push to `main` and every pull request (lint, format, tests without live LLM calls, docs sync) from M2; types checked by mypy in CI from M3 (built); layered architecture enforced by import-linter in CI from M3 (built) | M2 → M3 |
| NFR-13 | Operating budget | LLM ≤ $30/month (provider hard cap); AWS within free tier where possible | M1 |

---

## 10. Success metrics

Targets are initial hypotheses, reviewed once after the first eval numbers (M3) and recorded in §18.
Reviewed on 2026-12-24: no target changes. The first run is too small to move one: its 2.5 false
alarms per clean PR are 5 alarms in 2 PRs, and critical drift recall rests on 1 requirement. The gap
to 0.2 is a problem of the product, not of the target.

| Metric | Who cares | Target | Source |
|---|---|---|---|
| Requirement extraction recall / precision (planted requirements) | PM | ≥ 0.9 / ≥ 0.85 | Eval report |
| Drift recall, all categories / critical categories | Buyer | ≥ 0.75 / ≥ 0.85 by M7 | Eval report |
| False positives per PR on negative control | Developer (churn) | ≤ 0.2 | Eval report |
| Conflict detection recall on planted PRD-vs-comment contradictions | PM | ≥ 0.8 | Eval report (M7) |
| Prompt-injection cases resisted | Security | 100 % | Eval report |
| Cost: per document version extraction; per PR check (median, p95) | Pricing | NFR-3 | Ledger |
| Tokens saved by snapshot reuse (checks without re-reading the original) | Owner | reported | Ledger |
| Finding acceptance rate | Product | tracked from M7 | `feedback_signals` |

---

## 11. Delivery roadmap — phases, milestones, tools

Order since 2026-12-22 (ADR-0028): first a thin prototype through every needed technology, in the cloud by
the end of January 2027 (M3–M6), then depth (M7), then what users and evals ask for (M8). If a milestone overflows, its scope is cut
before its date moves; what is never cut from the prototype is listed in ADR-0028 (decision 2).

| ID | Phase | Dates | Increment | Features | Tools introduced | Exit |
|---|---|---|---|---|---|---|
| M0 | 1 | 20–26.09.2026 | Spike: criteria + diff → local model → verdicts on 3 cases | — | Python, Ollama, git | `drift_v0.py` score; first commit |
| M1 | 1 | 27.09–10.10 | Requirement extraction from Markdown; docx → snapshot + hash; git diff; 4 providers; ledger; CLI | F-01, F-02, F-03, F-07, F-08, F-09 (schema), F-15 | uv, pyproject, ruff, Pydantic, python-docx (own walker, OQ-8), pytest (unit tests), OpenAI SDK, Groq, Anthropic API | `v0.1.0`; cost baseline |
| M2 | 1 | 25.10–14.11 | Service: webhook, triggers + `/drift check`, config file, linking, approval command, PR comment; DB with document versions and requirements | F-04, F-05, F-06, F-12, F-13, F-14, F-48, F-02 (DB) | FastAPI, BackgroundTasks, smee.io, PostgreSQL + pgvector (Docker), Alembic, GitHub Actions (CI) | `v0.2.0`; sandbox PR commented; CI green. **Delivered (tag `v0.2.0`, 2026-11-24):** state in PostgreSQL behind `PRDRIFT_STORAGE=postgres` (Alembic `0001`–`0005`: documents and versions, requirements with carried-over IDs, per-requirement decisions, ledger, deliveries, check cache, run history with evidence, merged PRs, the PR comment id); `prdrift ingest --name`, `prdrift approve` / `reject`, `/drift approve` / `reject`; one check per PR at a time; one visible PR comment; cross-tenant test (NFR-8). Live sandbox run on the database: PR commented, a resent delivery dropped as a duplicate, a repeated `/drift check` from the cache with 0 LLM calls, the merge recorded |
| M3 | 1 | 29.11–28.12 | Multilingual retrieval over code; noise filter and the diff of large PRs; two-level evals and the first eval report; import-linter in CI; living checklist in Markdown. Moved to M7 (ADR-0028): the smoke eval gate in CI, the wider eval set, the structural skip | F-07, F-08, F-09, F-10, F-16, F-17, F-45 (Markdown) | sentence-transformers (multilingual, experiments only), NumPy, tree-sitter (`tree-sitter-language-pack`), embeddings on Cloudflare Workers AI and Voyage AI, pytest (full suite in CI), pandas, GitHub Actions, mypy, import-linter | `v0.3.0`; the first eval report. **Delivered (tag `v0.3.0`, 2026-12-28):** a webhook delivery counts as a duplicate only after its run finished, so a failed or dead run can be sent again (Alembic `0006`); one ingest per document at a time; a PR checked against the "Done when" section of its Jira card (F-05, F-06, Alembic `0007`); the living checklist from the CLI and inside the PR comment (F-45); mypy and import-linter in CI; `NOT_IN_THIS_PR` set only by a person (ADR-0024); the secret filter before every LLM and embedding call (NFR-6); the noise filter, the diff of large PRs and `NOT_VERIFIED` (F-07, F-08, ADR-0015); the check of a PR over the size cap on retrieved code (F-10, ADR-0025); embeddings in the ledger (F-15); the eval harness with 21 cases on two levels, and the cost per PR compared over eval runs (F-16). Release runs of 2026-12-28, reports in `evals/reports/`: the free default model has extraction recall 1.00 and precision 0.93, drift recall 0.90 and precision 0.95, but 2.5 false alarms per clean PR against the target of 0.2; Claude Opus 5.6 has 1.00 and 1.00, 0.95 and 1.00, no false alarm in the 2 clean PRs, and a median of $0.0175 per PR; Alembic up to `0015` |
| M4 | 1 | to 31.12.2026 | First public version: Streamlit demo and public repository (OQ-13). Text diagrams (F-46) and the repository hygiene audit moved to M7 | F-18, F-45 (view), F-48 (upload) | Streamlit | `v0.4.0`; repository public under the Functional Source License and renamed `prdrift` (OQ-13), README with numbers, demo. **Delivered (tag `v0.4.0`, 2027-01-01):** the demo page with ready PRDs in English and Hebrew, planted bugs, saved answers and a live run on Claude Haiku 5.5 with limits, at prdrift.streamlit.app; six models compared on the 21 eval cases; the `LICENSE`, the scan of the whole git history, the rename to `prdrift`, a short README. Not built: on the page, the upload of a Word file and the approval (F-18, F-04), the view of the checklist (F-45) and the upload of a registered document (F-48); the public page keeps nothing |
| M5 | 2 | to 16.01.2027 | The `investigate` agent with read-only tools, measured by evals; a human in the loop: the check pauses, a person answers on the browser page, the check goes on; decision log; own MCP server, run locally | F-26, F-22, F-21 and F-23 (without a tracker), F-04 (wording, defer), F-37 (local), F-45 (MCP) | LangGraph (interrupts), MCP SDK | `v0.5.0`; an uncertain requirement is investigated with every step visible, a person answers in the browser and the check goes on, an AI assistant calls the MCP server |
| M6 | 2 → 3 | to 30.01.2027 | The prototype in the cloud: Docker image and Compose; AWS account created now (ADR-0007, ADR-0028), a public URL and automatic deploy; the minimum security of that URL; Langfuse tracing with cost; the enforced budget per PR; retries and timeouts | F-36 (deploy), F-27 (budget per PR, minimum security), F-28 (Langfuse) | Docker, Docker Compose, AWS IAM, ECS Express Mode (Fargate), Secrets Manager, CloudWatch, PostgreSQL in the cloud (own ADR), GitHub Actions CD, Langfuse, tenacity | `v0.6.0`; the demo opens at a public URL, a push to `main` deploys it, every LLM step is traced with its cost, a check stops at its budget |
| M7 | 1 → 3 | 31.01–20.03.2027 | Depth, in this order: smoke eval gate in CI, real, Hebrew and injection cases, contract tests; the full security pass (threat model, guardrails, login and roles); token economy (structural skip, prompt caching, cascade); Jira comments and subtasks, questions, conflicts, manual test cases; **Google platform spike first**, then the Google Docs source and the PRD version diff; queue and worker, Bedrock, MCP on AWS; GitHub App, reports, evidence export. Text diagrams and the repository hygiene audit when there is room | F-11, F-16 (gate), F-17, F-20, F-21, F-23 – F-25, F-27, F-28, F-30, F-32, F-34 – F-38, F-40, F-46 (text) | RAGAS, OAuth2 (Jira, Google), JWT, Jira API / MCP, Google Docs / Drive API, Jev / Laya / Ollama System One (survey, ADR-0006), prompt caching, Batch API, OpenTelemetry, SQS, S3, Lambda + API Gateway (SAM), Bedrock | `v0.7.0`; a merge is blocked when quality falls; PM loop works on Jira; installable App; README "Cost" |
| M8 | 3 | 21.03–08.05.2027 | Improvements that users and evals ask for; one React screen (statuses, decision queue) only if it is needed | F-33 (one screen, if needed) | React, TypeScript (if needed) | `v1.0.0`; demo video |
| — | L | after M8 | Later | F-12 (button), F-19, F-29, F-31, F-33 (full dashboard), F-39, F-41 – F-44, F-45 (manual ticks), F-46 (draw.io / SVG, images), F-47 | — | — |

Cut from phases 2–3 on 2026-12-13 (owner: pass every milestone with the smallest slice first): Datadog,
DynamoDB, diagram transcription from draw.io / SVG / images, the PydanticAI and LlamaIndex
comparisons, F-29 PRD write-back (→ Later); Asana (F-19) → Later, Jira is the first tracker; F-40 evidence
export → M7. The Google Docs source (F-30) stays.

---

## 12. Evaluation plan

- **Generated cases** (ADR-0003 §5): an LLM writes a source PRD from known-good code, rewritten in
  a human style; the generator records every requirement it planted → ground truth for extraction.
  Programmatic mutations of code and PRD give ground truth for drift. Target **24 drift cases at
  M7** (extension to 40 at M8).
- **Mutation categories:** requirement tightened, code implements half; edge case added, not
  handled; default or limit changed; Non-Goal added that the code violates; requirement removed
  while code still does it; **rephrasing without meaning change → nothing to find**.
- **Negative control**, **prompt-injection cases** (3–4; the first is case 6) and **Hebrew cases** (source PRD passages
  and tracker comments in Hebrew) are mandatory.
- **Built so far (2026-12-24):** 21 cases, 15 drift and 6 extraction. 12 are generated from 5 base PRDs
  (two of them with correct code) by eight mutations: nothing changed (negative control), a function
  dropped, a rule flipped, a part of a requirement dropped, unrequested behaviour added, an unrelated
  file touched, a requirement planted, a sentence that is no requirement added. 9 are labelled by hand,
  one of them with a prompt injection. Hebrew is covered on the extraction level only; the other
  mutation categories above and the real cases below are planned.
- **Conflict cases (M7):** tracker comments that contradict the PRD; the product must ask, not guess.
- **Two different models:** the model that writes the PRD is never the model under test.
- **Data:** the main realistic source is **Python PEPs ↔ CPython pull requests** (a PEP is a real
  requirement document with a Specification section; PRs cite the PEP number). **5 real cases
  labelled by hand** are the anchor set that keeps synthetic numbers honest. Synthetic parts:
  generated docx files with review comments and a seeded Jira sandbox with Hebrew comments.
  Kubernetes KEPs ↔ Go pull requests are the second realistic source and prove the multi-language
  claim. **Only our own and public material**: nothing that belongs to a client or another company —
  not code, tickets, wording, processes or system names.
- **Report:** per level and category — recall, precision, FP per PR, $ and latency; committed to
  `evals/reports/`. Final numbers only on paid, pinned models.
- **Regression gate (planned, M7):** the smoke subset (F-16) runs in CI on every PR that touches prompts
  or code. Until then the evals are started by hand before every change of a prompt, a model or the
  agent is accepted (ADR-0028); the full set also runs before a milestone tag.

---

## 13. Risks and mitigations

| ID | Risk | Mitigation |
|---|---|---|
| R-1 | Scope: more features than a small team can finish | A thin prototype by the end of January 2027, depth after it (ADR-0028); scope is cut before a date moves; overflow goes to M8 |
| R-2 | Wrong requirement extraction poisons every PR check | Human approval of each requirement set; extraction measured separately in evals |
| R-3 | Stable IDs break when the PRD is rewritten | Match requirements across versions by meaning, show the match to the PM for confirmation |
| R-4 | LLM non-determinism | Temperature 0, pinned versions, repeated runs with spread |
| R-5 | Hebrew / mixed RTL text degrades retrieval | Multilingual embeddings; Hebrew eval cases |
| R-6 | Google platform limits (verified 2026-09-24): no suggestions and no anchored comments via API; full Drive scope is restricted; testing-mode tokens expire in 7 days | ADR-0007: `drive.file` + Picker; approved visible edits; spike as the first step of the Google Docs work (M7); docx tracked changes remain the full write-back path (write-back is Later, F-29) |
| R-7 | *(Later, F-31)* Generated tests are wrong or cannot import the project | Failures reported as "needs triage"; tests follow existing `conftest.py` conventions; Python only |
| R-8 | Prompt injection via PRD, comments or PR | F-17; case 6; eval cases |
| R-9 | API bills, also from strangers on the public URL | $30/month cap, per-PR cap (enforced from M6), access code and daily cap on our own public URL (M6); on the demo page (M4), which has no access code, one cheap model, 10 calls per visit, 60 calls and $0.10 in 24 hours for all visitors, and a separate key with a low monthly spending limit (ADR-0028); extraction once per version, small models in development |
| R-10 | Confidential material of a third party gets into the repository | Only our own and public material (§12); client data and real PRDs never enter any repository (ADR-0027) |
| R-11 | Competitors cover parts of the core. Verified 2026-09-25: CodeRabbit, Atlassian Rovo Dev, Bito, Qodo, Baz already check a PR against its ticket (Bito also flags out-of-scope changes); PRDone, Spectrace, ReqProof, Ketryx work on the requirement side. Re-checked 2026-11-12: two now check a PR against a spec *document*, not only a ticket — Qodo Spec Agent (research preview; one Confluence / Notion spec per review, linked from the PR or through its Jira / Linear ticket) and Prelint ("product drift": Markdown / YAML specs and ADRs, GitHub App); Prelint's wording also overlaps the PRDrift name (ADR-0009) | Position on what none of them documents: docx / Google Docs sources with comment threads, a human-approved atomic requirement list with stable IDs, `CONTRADICTED` apart from missing, verbatim evidence checked by code, feature state across merged PRs, the PM decision loop, published eval numbers, audit evidence (F-40). Re-verify at M4 |
| R-12 | Over-engineering | AP-3: no abstraction without a second implementation; every line must be easy to explain |
| R-13 | Eval data is unrealistic: no public set of Python code + docx PRD + tracker comments + PRs; LLM-generated cases measure the model against its own dialect | PEPs ↔ CPython as the realistic source; 5 hand-labelled anchor cases; synthetic data only for docx comments and tracker threads; report real and synthetic numbers separately |
| R-14 | AWS free plan (accounts created after 15.07.2025): up to $200 credits ($100 at the start, up to $100 earned), 6 months or until the credits run out, then the account closes automatically; NAT Gateway, a load balancer, an always-on container or RDS drain credits | Create the account in the middle of January 2027, when the cloud work starts, not earlier (ADR-0028); budget alarm on day one; no NAT Gateway; stop resources when idle; decide on the demo's life before the middle of July 2027 |
| R-15 | Question fatigue and PM non-response: the PM mutes the bot or items stay blocked forever; a misread free-text answer triggers the wrong action | F-21 limits (≤ 3 questions per PR, daily digest, expiry with default), structured answers, confirmation before any write |
| R-16 | Vision transcription invents or drops arrows and labels; a wrong transcript becomes a wrong requirement | Deterministic parsing whenever the source has text or XML (F-46); raster transcripts flagged "AI-transcribed" and approved by a human with the requirement set; eval cases with planted diagrams |
| R-17 | A PR author points the PR at another task or PRD (the link in the title, branch or body is their own text), so a requirement they would break is not checked | A link counts only for a task in the connected tracker; checks use approved lists only (F-04); the PR comment names the task and PRD version used, so a reviewer sees a wrong link. Remaining gap: a wrong task inside the same tracker is caught only by the reviewer |
| R-18 | A registered copy goes stale: the PM edits the original and forgets to upload it, and PRs are checked against an old approved list | The PR comment names the document version and its upload date (F-48); automatic change detection for Google Docs at M7 (F-02) |

---

## 14. Assumptions, constraints, dependencies

- Project code is written with AI assistance and must be easy to explain line by line.
- Development needs an ordinary computer without a GPU; Docker on Windows needs WSL2 and CPU
  virtualisation. The budget for models is in NFR-13; AWS stays within its 6-month free plan with up to
  $200 credits (account created in the middle of January 2027).
- Code analysis is language-agnostic via tree-sitter (ADR-0008). Eval sets cover Python (PEPs ↔
  CPython) and Go (KEPs); a C# set is optional. Generated automated tests are outside the
  prototype (F-31, F-43).
- External dependencies: GitHub, Jira, Google Docs/Drive APIs, model providers, AWS, Langfuse.

---

## 15. Open questions

| ID | Question | Decide by | Default until decided |
|---|---|---|---|
| OQ-1 | Dashboard colour palette and layout | M8, with the React screen (F-33) | Status table in §7.1 F-08 |
| OQ-2 | Where the PM answers by default: tracker comment or browser page | M7, with the Jira writes | The browser page until M7 (ADR-0028); then both, tracker first |
| OQ-3 | BYOK vs managed keys | M7 | Keep both possible |
| OQ-4 | Audience and price validation | conversations with teams, from M4 on | Hypothesis of 2026-12-13 (§2): regulated medtech, PRDrift as evidence next to the ALM; RA consultancies as a channel; startups are not the audience. 8–10 conversations and a free pilot. Whole-project audit mode (lifting NG-1) is decided after them |
| OQ-5 | SQLAlchemy 2.0 ORM vs psycopg with SQL | **Decided** 2026-11-11 | SQLAlchemy 2.0 + Alembic, 2.0 style only (`select()`, typed `Mapped[...]`), lazy loading off, autogenerated migrations reviewed by hand; table classes stay in the storage adapter, apart from the domain models (no SQLModel). Details: `docs/db_schema_draft.md` §6 |
| OQ-6 | Dashboard hosting: Amplify vs Vercel | Later, with the full dashboard (F-33) | Vercel |
| OQ-7 | System One decision models (Jev, Laya, Ollama System One) vs own rules / embedding classifier for relevance filter, comment filter and triage | M7, with the cascade (F-32) | Own rules (ADR-0003, ADR-0006) |
| OQ-8 | docx → Markdown converter: mammoth vs pandoc vs own python-docx walker | **Decided** 2026-10-05 | Own python-docx walker (`adapters/documents/docx_reader.py`): it reads the paragraph XML for comment positions, tracked changes and table rows, which python-docx has no public API for |
| OQ-9 | How does the product know which requirements belong to this PR (so `MISSING` is not noise)? | **Decided** 2026-11-08 | Option C+ (owner). The check prompt already limits `MISSING` to code the diff changes; an untouched area is `NOT_IN_THIS_PR`. The diff alone cannot tell "forgotten" from "planned for a later PR", so the PR comment shows contradictions and undocumented behaviour first and `MISSING` in an open section of its own, neutral wording, no block. From M5 a `DEFER(n)` decision removes the item from that section. A separate **feature-completion check** the PM runs before release re-checks every requirement against the full code. **Amended 2026-12-08 (ADR-0024):** `NOT_IN_THIS_PR` is now set only by a person; the model and the structural skip give `MISSING`, with the reason "no code of this PR relates to it" counted and folded inside the same neutral section (the folding is not built yet) |
| OQ-10 | Second Git host (Bitbucket, GitLab) and a CI mode for self-hosted Git behind a firewall (a step in the client's CI sends the diff to our API and receives the report) | Later (after M8); revisit in the conversations of OQ-4 if teams ask | GitHub only. A new host = new `DiffSource` + `Publisher` adapters and a webhook verifier; `domain/` and `application/` unchanged (AP-3). Note: Atlassian Rovo Dev (Code Reviewer) already checks a PR against the acceptance criteria of its Jira work item on Bitbucket (on by default) and on GitHub (switched on by an admin); a second host does not open a market free of it (re-checked 2026-11-12) |
| OQ-11 | Code text in our database: a planned `code_chunks` table would keep the full text of client code for search, which conflicts with ADR-0003 §4 (raw input is not persisted). Options: chunks only for the duration of one run; chunks with a TTL; vectors only, no text (loses keyword search) | **Decided** 2026-11-11 | Chunks, their text and embeddings live only in memory for one run; nothing of the client's code is stored beyond hashes and evidence quotes. Built and measured (ADR-0025): embedding 300 chunks through Cloudflare takes about 18 s, so nothing more is stored. Revisit only if re-embedding becomes slow or costly: then a TTL table keyed by repository and blob sha. Details: `docs/db_schema_draft.md` §6 |
| OQ-12 | Which Atlassian piece first: the Confluence source (F-39, now Later) or the Jira tracker (F-35)? In Jira companies the PRD usually lives in Confluence, so Jira without Confluence may link to a document we cannot read | conversations of OQ-4 | Updated 2026-12-13: Jira is the first tracker (ADR-0026; comments and writes at M7, ADR-0028), Google Docs at M7; Asana and Confluence Later. If these teams keep PRDs in Confluence, the Confluence source moves up to M7. Either is one adapter behind the `SourceDocumentStore` or `Tracker` port; `domain/` and `application/` unchanged (AP-12) |
| OQ-13 | Open core: what becomes public and what stays closed for the paid subscription? Options: (a) everything private; (b) two repositories — a public frame (readers, CLI, adapters, tests, eval harness, sample cases) and a private core (tuned prompts, labelled eval data, multi-tenant service, billing, integrations); (c) all code public under a source-available licence (FSL or BSL 1.1) that forbids competing commercial use. Before any repo goes public: scan the whole git history for secrets and personal data; check the licence with a lawyer before sales | **Decided** 2026-12-13 (owner) | Option (c), ADR-0027: all code public under the Functional Source License (FSL), one repository, no private core. Before publishing, the whole git history is scanned for secrets and personal data, and the repository is renamed `drift-detector` → `prdrift` (ADR-0009); a lawyer checks the licence only before sales. Client data and real PRDs never enter any repository |
| OQ-14 | Merge gate: should a PR wait for a PM decision on every `MISSING` item? Owner supports: PRDrift publishes a commit status ("2 requirements without a decision") until the PM answers each item with return to development, drop or next phase. PRDrift only reports; GitHub refuses the merge only if the client makes that check required. To settle then: `.prdrift.yml` setting (off / critical only / all, default off), lead override with a reason for an absent PM, a new decision outcome "requirement dropped" (none today), a change to NG-6, the F-21 question limits | M7, with the Jira writes | Not decided; NG-6 stays: advisory until then |
| OQ-15 | Phases of one feature under one source PRD: how are phases linked? To settle: how a PR learns the current phase, when a phase counts as closed, whether `MISSING` applies only to requirements of the current phase, what happens to phase numbers and evidence when a new PRD version arrives between phases | M7; until then a deferred requirement keeps its phase label and is not checked until a person brings it back by hand (M5) | `phase` on the requirement (F-03), changed by `DEFER(n)`; PRs are linked only through the document, never to each other; feature state per ADR-0016 |
| OQ-16 | Where does the check report live? Owner direction: the full report moves to the dashboard and is copied into the tracker task (Jira; Asana Later); the PR gets only a status and a link to the dashboard. Proposed form of the status: a GitHub commit status / check run in the PR checks list next to CI, with a Details link to the dashboard: `pending` while checking, `success` when nothing is contradicted, `failure` on `CONTRADICTED` or undocumented behaviour; `MISSING` alone does not fail (OQ-9). It blocks a merge only if the client makes the check required (OQ-14). A CI step in the client's pipeline is not needed for GitHub; it stays the self-hosted Git mode (OQ-10). To settle: the status wording and states, whether the PR keeps any comment, what the report looks like in a tracker task, and history ("changed since the last check (commit X)", unchanged requirements folded) — on the dashboard instead of the PR comment | M7, with the Jira writes | F-14 unchanged until then: one visible PR comment with the full table (a changed result moves to the bottom, ADR-0020); it is also the M4 demo |

---

## 16. Glossary

| Term | Meaning |
|---|---|
| Source PRD | The client's requirement document (docx, Google Doc) that the product analyses |
| Canonical snapshot | Markdown copy of the source PRD made by the product, with anchors back to the original; never edited by hand |
| Requirement (`REQ-ID`) | One atomic, testable statement extracted from the source PRD; its `REQ-ID` is a counter assigned by code (ADR-0014) |
| Acceptance criteria | Conditions a task must satisfy; here, requirements extracted from a small task |
| Diff / merge base | Line changes of a PR / the commit where the PR branch left its target branch |
| Drift | Mismatch between what the requirements say and what the code does |
| Living requirements checklist | Readable, annotated view of a feature's approved requirements with current status, evidence and decisions; generated, never hand-edited (F-45) |
| Grounding | Every claim cites a quote that exists in its source; code verifies the quote |
| Clarification request | A question to the PM with quotes and links from every conflicting source |
| Decision log | Stored PM answers, reused in later checks |
| Human in the loop | The workflow pauses until a person decides |
| Quality gate | Deterministic checks an LLM answer must pass |
| Cascade / tier | Cheap model first, expensive only when needed |
| Eval set / negative control | Cases with known answers / cases where nothing is wrong |
| RAG / dense search | Retrieve relevant text before asking the model / find it by closeness of meaning (embedding vectors), not by shared words |
| MCP | Model Context Protocol: a standard way to expose tools to AI agents |
| ReAct | Agent loop: reason → call a tool → observe → repeat |
| ADR | Architecture Decision Record |
| Tenant | One client organisation, isolated from others |
| Figure transcript | Text form of a diagram from the source PRD (Mermaid + list of facts), stored alongside the snapshot; AI-made ones are flagged and approved by a human (F-46) |

---

## 17. Change management and document sync

1. **English is canonical.** Any accepted change to scope, features, milestones, tools, metrics or
   architecture is first written here.
2. In the **same change**: bump the version (patch = wording, minor = feature/milestone/tool,
   major = direction), add a row to §18, update `PRD.ru.md` to the same version, and add an
   ADR + update `ARCHITECTURE.md` if architectural.
3. `python scripts/check_docs_sync.py` must pass (version, ID set, section count). It runs in CI;
   a pre-commit hook for it is planned.
4. A decision made in a conversation or a draft is not accepted until it is reflected here.
5. Code that only makes a description here out of date, with no new decision, is synced once per
   sprint by one docs change; until then `FLOW.md` describes the current code.

---

## 18. Change log

| Version | Date | Change |
|---|---|---|
| 1.0.0 | 2026-09-24 | First version |
| 2.0.0 | 2026-09-24 | Direction change (ADR-0004, ADR-0005): the source PRD (docx, Google Docs, with comments) becomes the main input; canonical Markdown snapshot with one-way sync and change detection; requirement extraction + human approval; product-manager loop (conflicts, clarification requests with quotes and links, decision log, actions: developer subtask, AI-marked PRD edit, deferral to phase N, wait); Asana first, Jira second; Hebrew; manual test cases + CSV; automated tests on request, uncommitted, run in the client's environment; dashboard statuses and reports; triggers, `/drift check`, `.drift-detector.yml`, merge-base diff. PDF excluded. Confluence/Notion, auditor export, mutation testing at scale moved to "Later". Product phases 1–3 mapped to milestones; features renumbered |
| 2.1.0 | 2026-09-24 | ADR-0006: Jev and Laya re-checked; OQ-7 reworded (insertion points: relevance filter, comment filter, triage); Jev / Laya added to M6 survey tools; F-44 zero-egress mode added to "Later" |
| 2.2.0 | 2026-09-24 | Pre-mortem: R-6 updated with verified Google limits; new R-13 (eval data realism), R-14 (AWS free plan), R-15 (question fatigue); eval data = PEPs ↔ CPython + 5 hand-labelled cases; F-21 anti-fatigue and structured answers; F-29/F-30 Google Docs write-back and scopes per ADR-0007; OQ-9 (which requirements belong to a PR); Google spike as the first step of the Google work; AWS account only when the cloud work starts |
| 2.3.0 | 2026-09-24 | ADR-0008: code analysis for any language via tree-sitter instead of Python-only `ast` (F-10, M3 tools, §12 data: KEPs ↔ Go PRs as a full second source, §14). Automated tests stay Python-only |
| 2.4.0 | 2026-09-24 | Owner decision: generated automated tests (F-31) removed from the prototype and moved to "Later" (design kept in ADR-0005); summary, G-5, NG-3, NG-9, US-7, flow D, metrics, M6 (gets Docker Compose and an overflow buffer), §12, R-7, §14 and glossary updated. Manual test cases (F-25) stay |
| 2.5.0 | 2026-09-25 | Product renamed **PRDrift** (ADR-0009): title, summary, `.prdrift.yml`, write-back author "PRDrift (AI)"; commands `/drift …` kept. New feature F-45 living requirements checklist (ADR-0010) with G-9, US-10, flows A/B, F-37 MCP `get_requirements_checklist`, glossary. R-11 updated with the 2026-09-25 competitor check |
| 2.5.1 | 2026-09-29 | OQ-10 added: second Git host (Bitbucket, GitLab) and CI mode for self-hosted Git — Later; prototype stays GitHub-only |
| 2.5.2 | 2026-09-29 | OQ-11 added: how long client code text may be stored for retrieval (`code_chunks` vs ADR-0003 §4) — decide at M3 |
| 2.5.3 | 2026-09-29 | F-03: requirement categories v1 listed with rationale and a review rule at the first evals |
| 2.6.0 | 2026-09-30 | New F-46: diagrams (UML) in the source PRD become figure transcripts (Mermaid + facts) stored alongside the snapshot; text diagrams at M3, draw.io / SVG and vision transcription at M6; chunking rule for figures; R-16; glossary. ADR-0011 |
| 2.6.1 | 2026-10-01 | ADR-0006 amended: Ollama System One (local Jev-style endpoint, Ollama 0.35; Nimble 9B, Tev1 4B / 0.8B) added as a third decision-model candidate in OQ-7, F-44 and M6 survey tools; criteria: CPU latency per model size, Hebrew quality |
| 2.6.2 | 2026-10-19 | OQ-12 added: Confluence source vs Jira tracker — which first; decide in the conversations of OQ-4; plan unchanged until then |
| 2.6.3 | 2026-10-22 | Docs follow the code: OQ-8 decided (own python-docx walker, not mammoth); M1 tools list pytest; M3 keeps pytest for contract tests and the full CI suite |
| 2.7.0 | 2026-10-23 | The whole schedule moves 2 weeks (M2 25.10–14.11 … M8 07.03–24.04.2027). F-03: `REQ-ID` assigned by code as a counter, identity by quote hash (ADR-0014). CI moves to M2 (NFR-12, M2 tools and exit, §17); import-linter stays M3. F-17 starts at M2: one-pass prompt assembly, neutralised closing tags, injection case 6 before the first PR comment (NFR-6, §12, R-8). OQ-13 open core vs public repo, decide at M4 |
| 2.8.0 | 2026-10-31 | Quality and security practices added: smoke eval gate in CI at M3 (F-16, §12, M3); OWASP Top 10 for LLM Applications and a STRIDE threat model at M6 (NFR-6, M6) |
| 2.9.0 | 2026-11-01 | M2 reordered: first webhook → linking via `.prdrift.yml` → check → PR comment with no database, then the database and the approval command; F-45 Markdown checklist moves from M2 to M3 (F-45, M3). Milestone dates unchanged |
| 2.10.0 | 2026-11-05 | Large PRs (ADR-0015): F-07 — M2 skips a PR whose one-request diff GitHub refuses (`406`) with a clear comment; from M3 the diff is assembled from the changed-file list after ignored paths and noise are dropped. F-08 — new status `NOT_VERIFIED` for requirements whose evidence may sit in files PRDrift did not read. Flow B step 2 updated. Schedule unchanged |
| 2.10.1 | 2026-11-05 | F-47 added to §7.4 Later: asset change summary for asset-driven repositories (Unity first) — a deterministic parser of serialized asset diffs, image paths only; built only when such clients appear (ADR-0015) |
| 2.10.2 | 2026-11-08 | R-17 added: the PR ↔ task link is text written by the PR author. F-06 — from M5 a link counts only for a task in the connected tracker, and the PR comment names the task and PRD version used |
| 2.11.0 | 2026-11-08 | OQ-9 decided: option C+ (`MISSING` in an open, neutral section of the PR comment, F-08, F-14). ADR-0016: feature state counts only `DONE` / `CONTRADICTED` from merged PRs, each `DONE` keeps evidence, a merged PR is recorded from the `closed` event (F-08, F-12). OQ-14 (merge gate, decide at M5) and OQ-15 (phases of one feature) added |
| 2.12.0 | 2026-11-08 | ADR-0017: a source PRD is registered with PRDrift and the repository keeps only the link (F-48, F-06, F-13, flow A). A file in the repository stays supported for teams that keep specifications next to code. R-18 added (a registered copy goes stale) |
| 2.12.1 | 2026-11-11 | OQ-16 added: where the check report lives — owner direction: full report on the dashboard + tracker task, the PR gets a status with a link; decide at M5; F-14 unchanged until the dashboard exists |
| 2.13.0 | 2026-11-11 | M2 database schema drafted (`docs/db_schema_draft.md`). OQ-5 decided: SQLAlchemy 2.0 + Alembic. OQ-11 decided: client code text only in memory for one run. Postgres Row-Level Security added at M7, before a second tenant; until then isolation = `tenant_id` in every query + composite foreign keys + the NFR-8 cross-tenant test |
| 2.13.1 | 2026-11-12 | OQ-10 note corrected: Rovo Dev checks acceptance criteria on GitHub too (opt-in), not only on Bitbucket. R-11 re-checked: Qodo Spec Agent and Prelint check a PR against a spec document; position sharpened |
| 2.13.2 | 2026-11-19 | F-03: requirement IDs are carried over between document versions in the database storage (`PRDRIFT_STORAGE=postgres`); the file storage of local runs numbers every version from `REQ-001` (no document identity across versions) |
| 2.14.0 | 2026-11-21 | F-04 built for M2 with one decision per requirement (ADR-0018): `/drift approve`, `/drift reject` with a reason, `prdrift approve`; a decision stays in force while its PRD sentence is unchanged, so new readings and lost requirements are shown but stay checked; only new sentences wait; `prd:` files need approval too; file storage checks are marked unapproved. F-03: IDs are carried over from the accepted requirements first (ADR-0014) |
| 2.15.0 | 2026-11-22 | F-14: one visible PR comment instead of one comment updated in place (ADR-0020). The same result (same fingerprint: the body without run id and cost) updates the comment; a changed result minimizes it as outdated and adds a new one at the bottom. The comment id is stored per PR, so a PR with more than 3000 comments no longer gets a new comment on every run |
| 2.15.1 | 2026-11-24 | §11 M2: what was delivered, checked by a live sandbox run on the database storage (comment from a database-backed run, duplicate delivery dropped, cache hit with 0 LLM calls, merge recorded). No requirement changed; the version tag comes separately |
| 2.15.2 | 2026-11-24 | §11 M2: tag `v0.2.0` set, release notes in `docs/releases/v0.2.0.md`. No requirement changed |
| 2.16.0 | 2026-11-26 | Owner decision 2026-11-25: §11 milestones M3–M8 move 2 weeks (M3 29.11–26.12 … M8 21.03–08.05.2027); the gate "no eval numbers, no next step" unchanged. Reliability fixes from an external architecture review are in ARCHITECTURE 2.13.0 and ADR-0007 (amended); no requirement changed |
| 2.17.0 | 2026-11-28 | ADR-0021: Jira is the first tracker PRDrift reads task text from, moved up from M7 for one use: the "Done when" section of a card, read only, registered as `jira:{KEY}` (F-05); a branch key links a PR to its card only for the project named in `.prdrift.yml` (F-06, R-17). Stopgap for cards written to one template; comments, free text and writes stay with F-05, F-19 – F-22 and F-35 |
| 2.18.0 | 2026-12-02 | ADR-0022: the default embedding model is `BAAI/bge-m3`, chosen by measurement on Hebrew-first requirement pairs (best Hebrew retrieval, reads up to 8192 tokens); `paraphrase-multilingual-MiniLM-L12-v2` is the fallback for short texts only. F-10 names the default |
| 2.18.1 | 2026-12-02 | ADR-0022 wording corrected after an outside review: bge-m3 is not first in every direction (en→he 0.94 against 0.97 for MiniLM), it was chosen for good Hebrew retrieval together with 8192 tokens of input; for code the choice stays a hypothesis until requirement ↔ code-chunk pairs are measured. The "best Hebrew retrieval" in the 2.18.0 row overstates it. No requirement changed |
| 2.18.2 | 2026-12-02 | ADR-0022: a stored vector keeps its model name and its exact model revision (Hugging Face commit hash); vectors of two revisions of one model are never compared. No requirement changed |
| 2.20.0 | 2026-12-08 | ADR-0024 (owner): only a person sets `NOT_IN_THIS_PR`; whatever the check does not find is `MISSING` with a reason (F-08, F-11, flow B, OQ-9 amended) |
| 2.19.0 | 2026-12-03 | Docs checked against the code of the sprint (DRIFT-40 – DRIFT-44). §11 M3 lists what is delivered and what is not. F-45: the checklist is a section inside the PR comment, not a link; its planned fields are named. F-10, F-12, F-13, F-48 and NFR-12 say what is built and what is planned. US-2 follows F-14 (one visible comment). §17: descriptions are synced once per sprint. No requirement changed |
| 2.21.0 | 2026-12-21 | Product review 2026-12-13 (owner). Audience hypothesis: regulated medtech, PRDrift as evidence next to the ALM, RA consultancies as a channel, startups not the audience (§2, P-2, OQ-4). Jira is the first tracker in M5 (F-35 core moves from M7 to §7.2), Asana (F-19) moves to Later (OQ-12, OQ-16, F-27, §12). Scope cut: Datadog (F-28, §14), DynamoDB, diagram transcription from draw.io / SVG / images (F-46), the PydanticAI and LlamaIndex comparisons, F-29 PRD write-back (→ Later; F-23, US-4, flow C); F-40 evidence export moves to M7 and leaves NG-9; F-30 Google Docs stays. Text diagrams (F-46) and the repository hygiene audit move from M3 to M4. OQ-13 decided: everything public under the Functional Source License, one repository, renamed `prdrift` at publication. §11 rows M3–M7 and the Later row updated; dates unchanged |
| 2.21.1 | 2026-12-21 | Consistency with ADR-0026 and ADR-0027: F-35 no longer promises a tracker port in M5 (the port comes with a second tracker, AP-3); F-35, F-19 and OQ-12 cite ADR-0026, OQ-13 cites ADR-0027 |
| 2.22.0 | 2026-12-24 | Docs checked against the code of Sprints 3–5 (DRIFT-48 – DRIFT-98, DRIFT-107). F-04: a requirement whose quote is not in the PRD is never checked and cannot be accepted. F-10 follows ADR-0025: code search only for a PR over the size cap, dense search, 20 chunks per requirement, one model per mode; hybrid search, the reranker and the search over PRD sections are gone. F-07, F-08, F-09, F-15, F-16, NFR-6 and NFR-12 say what is built; F-11 and the smoke eval gate stay planned. F-09: lines in the middle of a code quote may be left out. NFR-9: a failed code search is told in the PR comment. §11 M3 lists what is delivered, with the first eval numbers, and what is not. §12: the cases built so far. §10: targets reviewed after the first eval numbers, none changed. No milestone moved |
| 2.23.0 | 2026-12-25 | New milestone order (owner 2026-12-22, ADR-0028): a thin prototype in the cloud by the end of January 2027, then depth. M3 ends with the first eval report; the CI eval gate, the wider eval set and the structural skip move to M7 (F-11, F-16). M4 = Streamlit demo and public repository; text diagrams (F-46) and the hygiene audit move to M7. M5 = the `investigate` agent, a human in the loop on the browser page, decision log, local MCP server; Jira writes, conflicts, questions in the tracker, manual test cases and the PRD version diff move to M7 (F-20, F-21, F-23 – F-25, F-35). M6 = Docker, AWS public URL, minimum security, Langfuse, budget per PR (F-27, F-28, F-36); Google Docs, the cascade, login and the full security pass move to M7. M8 = improvements, one React screen only if asked; the full Next.js dashboard, the dashboard button and manual ticks move to Later (F-12, F-33, F-45). Phases no longer set the order of work. AWS: ECS Express Mode instead of App Runner, the account in the middle of January 2027 (R-14). The deadline of the drift recall target moves from M6 to M7. OQ-1, OQ-2, OQ-6, OQ-7, OQ-12, OQ-14 – OQ-16 get new decision points |
| 2.23.1 | 2026-12-25 | Wording after a review of the docs. F-04 and F-09: `POST /v1/checks` gets no PRD text, so it does not verify the PRD quote. F-23: the reminder of a waiting item comes at M7 with the scheduler. No requirement or milestone changed |
| 2.23.2 | 2026-12-28 | §11 M3: delivered with the tag `v0.3.0`, release notes in `docs/releases/v0.3.0.md`, the numbers of the release eval runs. No requirement changed |
| 2.23.3 | 2026-12-31 | Wording for public readers: dates and milestones instead of internal week numbers, no links to files outside this repository, §2 and OQ-4 shortened. No feature or milestone changed |
| 2.23.4 | 2027-01-01 | NG-8 names its exception: the free code search uses Qwen3 (ADR-0025). Nothing in the product changed |
| 2.23.5 | 2027-01-01 | §11 M4: delivered with the tag `v0.4.0`, release notes in `docs/releases/v0.4.0.md`; the row also says what the demo page does not do. No requirement changed |
| 2.23.6 | 2027-01-01 | R-9, F-27 and §11 M4 say how the live run of the public demo page is protected: limits and a separate key instead of an access code (ADR-0028, rule 3). The rule for the public URL of M6 stays |
| 2.23.7 | 2027-01-01 | NG-8 says what it means for a public demo: an open Chinese model gives no answers there, but the comparison of models may show its eval numbers. Nothing in the product changed |
