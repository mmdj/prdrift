# ADR-0005 — Generated automated tests run only in the client's environment, on request, uncommitted

**Date:** 2026-09-24 · **Status:** accepted — **deferred**: F-31 removed from the prototype on
2026-09-24 (PRD 2.4.0); this design applies when the feature is picked up · **PRD:** 2.0.0 (F-31, NG-3)

## Context

The owner wants automated tests generated for a PR, run, and summarised as pass/fail per
requirement. Running client code on our infrastructure means remote code execution risk (a PR,
possibly from a fork, can run anything with our secrets and other tenants' data), per-repository
environments we cannot reproduce, and a red flag in every buyer security review. The owner also
wants the tests generated only on request and not committed — the developer decides.

## Decision

1. Tests are generated **on request** (`/drift tests` or CLI) into `tests/drift_generated/`, one
   file per changed module, following the repo's existing `conftest.py` conventions. Python/pytest
   only in the prototype.
2. **We never commit them.** Local mode: the CLI writes the files and adds the folder to
   `.git/info/exclude`. CI mode: files are delivered as a workflow artifact.
3. **Execution happens only on the developer's machine or in the client's CI** (a reusable workflow
   `ci_templates/drift-tests.yml` installed once by the client). We read JUnit XML — locally via
   the CLI or via the GitHub API — and publish a report per `REQ-ID`.
4. A failing generated test is reported as "needs triage", never as a confirmed bug.
5. On our **own** eval repositories we run generated tests in an isolated container without
   network to measure usefulness (pass on correct code, fail on mutated code).

## Consequences

- NG-3 is precise: "no client code on our infrastructure", not "no tests".
- The client installs one workflow file for CI mode; local mode needs nothing.
- Rejected: running tests in our sandbox (security and environment cost); committing tests to the
  PR automatically (the owner wants the developer to decide); embedding tests into production
  classes (against universal test layout conventions).
