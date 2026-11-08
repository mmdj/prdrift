# ADR-0017 — Source PRDs are registered with PRDrift; the repository keeps only the link

**Date:** 2026-11-08 · **Status:** accepted · **PRD:** 2.12.0 (F-48, F-06, F-13, F-04, R-18) ·
**Related:** ADR-0004 (source PRD first), ADR-0007 (Google limits), ADR-0014 (stable requirement identity)

## Context

The first service flow finds a PRD through `prd:` in `.prdrift.yml`: a file in the repository, read
at the base commit. Buyers keep PRDs in Word or Google Docs, not in Git, so this path fits almost
none of them, and the tracker and Google Docs integrations arrive only at M5 and M6.

A PR check does not need the document itself: it uses only the approved requirement list (F-04),
which is already stored. Where a document came from matters once, when it is loaded.

## Options

- Keep the plan: every demo before M6 shows a path clients do not have.
- Move Google Docs earlier: the most real path, but OAuth and the platform limits move the schedule.
- Register the document: no OAuth; docx reading, snapshots and extraction already exist.

## Decision

- A source PRD is registered once under a name unique per tenant. First source: `prdrift ingest` with
  a name (M2). Streamlit upload, Drive/Docs links and the dashboard are later sources of the same record.
- `.prdrift.yml` keeps only the link. A `documents` entry has exactly one of `document:` (a registered
  name) and `prd:` (a file in the repository), plus `paths`.
- A new upload under the same name is a new version: the unchanged-hash check applies, and a changed
  document needs a new approval. Until then checks use the last approved list.
- A PR check loads the approved list by name, inside the tenant, and reads no document.
- An unknown name, or a document with no approved list, gives a clear PR comment and no check.
- `prd:` stays for teams that keep specifications next to code, and for the sandbox.

## Consequences

- A real `.docx` PRD works at M2 without Google access.
- The name comes from a config in the client's repository, so the lookup is always scoped by tenant
  (NFR-8): one client can never name another client's document.
- A registered copy can go stale (R-18): the PR comment shows the version and upload date, and
  automatic change detection arrives with Google Docs.
- `RepositoryConfig` and the check flow change together with the database; `find_linked_documents`
  stays as it is, because it works on `paths`.
