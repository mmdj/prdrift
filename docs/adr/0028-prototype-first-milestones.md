# ADR-0028 — Milestone order: a thin prototype in the cloud first, depth after it

**Date:** 2026-12-25 · **Status:** accepted (owner, 2026-12-25) ·
**PRD:** 2.23.0 (§11, F-04, F-06, F-09, F-11, F-12, F-16, F-17, F-20 – F-28, F-30, F-32, F-33, F-35 –
F-37, F-45, F-46, F-48) ·
**Amends:** ADR-0004 (decision 7: phases), ADR-0007 (decisions 3 and 4: when the Google spike and the
AWS account come), ADR-0010, ADR-0011 and ADR-0018 (milestones of the views, of text diagrams and of
the later approval steps), ADR-0020 and ADR-0024 (the merge gate and the phases of one feature are
decided at M7), ADR-0021 and ADR-0026 (Jira stays the first tracker, writing to it moves to M7) · **Related:** ADR-0027 (public repository)

## Context

Until now the milestones followed the product phases of ADR-0004: finish the core, then the whole
product-manager loop, then the cloud and the dashboard. In that order the agent and the human in the
loop came in M5, but only together with Jira writes, conflicts and test cases. A public URL came in
M7, at the end of March 2027.

Two facts speak against it:

- **The order of value.** The agent, the human in the loop and the cloud deployment make the product
  usable, and they came late, while the last milestone went to a full dashboard, which a simple page
  can replace for a long time.
- **Feedback.** Users and eval reports show what to improve. They can do so only when there is a
  working product to look at, and three months of that are worth more than three more finished
  features.

## Options

1. **Keep the order.** Every milestone is deep, but the public URL comes at the end of March.
2. **A thin prototype through every needed technology first, then depth.** By the end of January 2027
   the product runs in the cloud with an agent, a human in the loop, an MCP server and tracing. Each
   first version is shallow.
3. **Skip parts for good** (for example Jira writes and Google Docs). Fastest, but the product loses
   the loop that makes it different from a PR review bot (PRD R-11).

## Decision

**Option 2.** The new order, with the exit of each milestone:

| Milestone | By | What it adds | Moved out of it |
|---|---|---|---|
| M3 `v0.3.0` | 28.12.2026 | the first eval report | to M7: the eval gate in CI, real and wider eval cases, the structural skip |
| M4 `v0.4.0` | 31.12.2026 | Streamlit demo (F-18), public repository | to M7: text diagrams (F-46), the hygiene audit |
| M5 `v0.5.0` | 16.01.2027 | the `investigate` agent and a human in the loop (F-26), answers given in the browser page, decision log (F-22), our own MCP server run locally (F-37) | to M7: Jira writes, conflicts, questions in the tracker, manual test cases, the PRD version diff |
| M6 `v0.6.0` | 30.01.2027 | Docker, AWS with a public URL and automatic deploy (from F-36), the minimum security for it, Langfuse (F-28), the enforced budget per PR (from F-27) | to M7: login and roles, the full security pass, the model cascade, Google Docs |
| M7 `v0.7.0` | 20.03.2027 | depth: eval gate and real cases, full security pass, token economy, Jira writes, Google Docs (F-30), queue and worker, GitHub App, evidence export (F-40) | — |
| M8 `v1.0.0` | 08.05.2027 | improvements that users and evals ask for; one React screen only if it is needed | to Later: the full Next.js dashboard |

Rules that come with it:

1. **Product phases stay as groups of features, not as an order of delivery.** ADR-0004 decision 7
   said that phase 2 starts after phase 1 is complete. Now one milestone may take a thin slice of
   several phases: M5 and M6 do.
2. **Thin does not mean unsafe.** Four things are not cut from the prototype: the scan of the git
   history before the repository goes public (ADR-0027), keys outside the code, a spending limit, and
   the quote gate on every answer, the agent's answers included.
3. **Minimum security of the public URL (M6), all of it before the URL opens:** keys in an AWS secret
   store; an access code for every run that costs money; a daily cap on such runs; a billing alarm;
   cloud roles with only the rights they need. The REST API has no login until M7, so only the demo
   page is reachable from outside.
   **The demo page of M4 opened earlier and has its own rule (added 2027-01-01).** It runs on Streamlit
   Community Cloud and anyone can start a live check there, without a sign-in or an access code: a sign-in
   and its secrets would add risk and work, and give a visitor little. What protects the money instead: one
   cheap model (Claude Haiku 5.5, about $0.0006 a call); short texts only; 10 calls per visit, and 60 calls
   and $0.10 in 24 hours for all visitors; a key made only for this page, in a workspace of its own with a
   low monthly spending limit. A restart of the hosting resets the counters, so the limit of the workspace
   is the real protection. The key is the only secret there. The page saves no text of a visitor; the
   model provider gets it, and the page says so.
4. **Until the eval gate runs in CI (M7), evals are started by hand** before every change of a prompt,
   a model or the agent is accepted.
5. **AWS account (changes ADR-0007 decision 4):** created in the middle of January 2027, at the start
   of the cloud work, not in February. The free plan then ends in the middle of July 2027, or
   earlier if the credits run out ($100 at the start, up to $100 more for trying key services).
   The rest of that decision holds: budget alarm on day one, no NAT Gateway, idle resources stopped,
   and a decision to upgrade or tear down before the plan ends.
6. **Container service: Amazon ECS Express Mode on Fargate, not App Runner.** AWS closed App Runner to
   new customers on 30.04.2026 and recommends Express Mode in its place. From a container image it
   creates a Fargate service, a load balancer with an HTTPS address and auto scaling. Express Mode
   itself is free; the container and the load balancer are paid by the hour, so both use up the free
   credits even without visitors. The database in the cloud (RDS or an outside Postgres) gets its own
   ADR in M6.
7. **Google platform spike (changes ADR-0007 decision 3):** still the first step of the Google Docs
   work, now in M7.
8. **Jira (changes ADR-0026):** it stays the first tracker and Asana stays Later. M5 writes nothing to
   Jira: the person answers in the browser page. Reading tasks and comments, writing comments and
   subtasks, the write scope of the token and OAuth come in M7, and the one-card reader of
   ADR-0021 stays until then.

## Consequences

- From the end of January 2027 there is a public address, an agent with visible steps, eval numbers
  and traces to show.
- First versions are shallow, and the docs must say so: what is planned is called planned.
- Until M7 the product manager's loop has no tracker. Questions wait on the page, and nobody is
  notified. A pilot with a real team needs M7.
- Until M7 a drop in quality is caught only if somebody runs the evals (rule 4).
- The free plan starts a month earlier and ends a month earlier.
- M7 becomes the largest milestone. If it does not fit, its order decides what waits: the eval gate and
  security come first, evidence export last.
- Without the Next.js dashboard, the Streamlit page stays the only user interface unless M8 adds the
  one React screen.

## Sources

docs.aws.amazon.com/apprunner/latest/dg/apprunner-availability-change.html;
docs.aws.amazon.com/AmazonECS/latest/developerguide/express-service-overview.html;
infoq.com/news/2026/04/aws-deprecates-workmail-apprunne (the closing date; the AWS page confirms the
closure without a date); aws.amazon.com/free (credits, length of the free plan). Checked on 2026-12-25.
