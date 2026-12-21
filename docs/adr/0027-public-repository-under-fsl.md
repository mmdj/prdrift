# ADR-0027 — One public repository under the Functional Source License

**Date:** 2026-12-21 · **Status:** accepted · **PRD:** 2.21.0 (OQ-13, M4) ·
**Related:** ADR-0009 (product name; repository rename deferred)

## Context

OQ-13 asked what becomes public for the portfolio and what stays closed for a paid product. The
options were: (a) everything private, interviewers get temporary read access; (b) two repositories,
a public frame and a private core with tuned prompts, labelled eval data and the multi-tenant
service; (c) all code public under a source-available licence that forbids competing commercial use.

The repository is the owner's portfolio: a hiring reviewer must be able to read all of it without
asking. A private core would hide exactly the parts that show the most work (prompts, evals, the
check), and two repositories double the CI, docs and release work. ADR-0009 also left the rename of
`mmdj/drift-detector` to `prdrift` open until the repository goes public.

## Decision

- **Option (c): all code public in one repository, under the Functional Source License (FSL).** FSL
  allows reading, running and changing the code for any purpose except a competing commercial
  product, and each release turns into a permissive open source licence after two years. No private
  core.
- **Before the repository goes public, the whole git history is scanned** for secrets and personal
  data (a secret scanner over every commit, plus a manual check of eval data and fixtures). A hit is
  removed from history before publishing, and a leaked secret is revoked in any case.
- **The repository is renamed `drift-detector` → `prdrift` at publication** (follow-up to ADR-0009),
  together with the local folder. GitHub redirects the old URL.
- **Client data and real PRDs never enter any repository**, public or not. Eval data stays
  synthetic or taken from public sources.
- A lawyer checks the licence only before the first sale, not before publishing.

## Consequences

- M4 adds a `LICENSE` file (FSL), the history scan and the rename to its release steps.
- Every committed file must be fit for strangers to read: no personal paths, names of former
  employers or private URLs (repo rule 6 already covers the employer).
- A competitor may read the prompts and the eval method; the licence limits copying into a
  competing service, and the portfolio value outweighs the risk at this stage.
- If a paying customer later needs closed parts (for example a hosted multi-tenant service), they
  are built in a separate private repository then; this ADR does not plan for it.
