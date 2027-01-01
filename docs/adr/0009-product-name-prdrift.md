# ADR-0009 — Product name: PRDrift

**Date:** 2026-09-25 · **Status:** accepted · **PRD:** 2.5.0 · **Follow-up:** ADR-0027 (rename at publication)

## Context

The working name "Drift Detector" was checked on 2026-09-25. Problems:

- "Drift" is already a category word in three markets: infrastructure drift (Terraform, Spacelift,
  env0), ML data/model drift (Evidently, Arize, WhyLabs) and API drift. People who
  work with AI read "drift detector" as ML monitoring first.
- "Drift" is also Salesloft's chatbot brand, linked to the August 2025 OAuth-token breach — a bad
  association for a product that asks regulated clients for OAuth access.
- Several GitHub repositories are already named `drift-detector`.
- "Detector" describes only one step; the product also approves requirements, runs a PM decision
  loop and keeps evidence.

About 60 alternatives were searched (spec-, req-, trace-, proof-, audit-, PRD- families); most were
taken, and the search surfaced new competitors (PRDone, ReqProof, MergeAudit, Spectrace).

## Decision

1. The product is named **PRDrift**. It reads as "PR drift" (what is detected) and contains
   "PRD" + "rift" (the gap between the requirement document and the code). No product with this
   name was found; "PR drift" appears only as a generic phrase.
2. Identifiers: Python package `src/prdrift/`, config file `.prdrift.yml`, write-back author
   "PRDrift (AI)". Target repository and folder name `prdrift`; **the rename of the GitHub
   repository (`mmdj/drift-detector`) and the local folder is deferred by the owner (2026-09-25)** —
   until then all paths stay `drift-detector/`. Do it before the repository goes public.
   Done on 2027-01-01.
3. Kept on purpose: comment commands `/drift check`, `/drift approve` (short, and "drift" is the
   concept), folder `tests/drift_generated/`, MCP tool `check_pr_drift`, and the glossary term
   "drift".
4. For regulated buyers the name is paired with a descriptor, e.g. "PRDrift — requirement
   evidence before your audit".
5. Earlier ADRs keep the old name as historical text; this ADR supersedes their naming.

## Consequences

- Rename is cheap now: one private commit exists; GitHub redirects the old repository URL after a
  rename. After publication a rename would cost links and search history.
- Trademark (USPTO, EUIPO) and domain checks are still open — do them before the
  first sale (owner, 2026-12-31; before that: before the public launch), when a rename starts to cost
  money.
- "PR" also means public relations, so web search for the name is noisy; the descriptor and the
  GitHub topic tags carry discoverability.
