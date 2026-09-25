# ADR-0002 — Architecture style: layered "ports and adapters lite", workflow first

**Date:** 2026-09-24 · **Status:** accepted

## Context

The product must end as a production-grade service (webhook ingress, queue, worker, database,
LLM providers, tracker, MCP, dashboard) but is built incrementally by an owner learning Python in
parallel. The architecture must be industry-standard and explainable in interviews, without
abstractions the owner cannot yet justify.

## Decision

1. **Layers:** `domain` (pure logic, no I/O) → `application` (use cases + ports) → `adapters`
   (I/O implementations) → `entrypoints` (CLI, FastAPI, worker, Lambda, MCP server). Dependency
   rule enforced by import-linter from week 11.
2. **Ports only where justified:** a `typing.Protocol` is introduced only when ≥ 2 real
   implementations exist or a test needs a fake — LLM client (4 providers at week 4), diff source
   (local git + GitHub), requirement source (file, GitHub issue, tracker via MCP), job queue
   (in-process + SQS), run repository (Postgres + in-memory fake). Everything else, including
   `triage`, stays a plain function (consistent with ADR-0003 §3.1).
3. **Workflow first:** the analysis is a deterministic pipeline. LangGraph (weeks 14–15) hosts the
   same steps as nodes; only the `investigate` node is an agentic ReAct loop, with read-only tools.
4. **Thin ingress, heavy worker:** webhook handling is `application/ingest_webhook.py`, reused by a
   FastAPI route (weeks 5–20) and an AWS Lambda (week 21+).
5. Final container set and code layout: `ARCHITECTURE.md` §3–§4.

## Consequences

- The core is unit-testable without network or database; adapters are swapped without touching it
  (e.g. Ollama → Bedrock, BackgroundTasks → SQS).
- Week-2 spike code (`drift_v0.py`) does not follow the structure; it moves to `experiments/` in
  week 3 when the package skeleton is created (week 3 Python topic: modules and imports).
- Rejected alternatives: a single-file app (does not survive webhooks + queue + tests); full
  hexagonal/DDD with interfaces everywhere (abstractions without second implementations);
  agent-first design (non-deterministic, expensive, hard to evaluate); microservices per step
  (operational cost with no benefit at this scale).
