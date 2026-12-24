# ADR-0015 — Large PRs: list files first, filter, then assemble the diff

**Date:** 2026-11-05 · **Status:** accepted · **PRD:** 2.10.0 (F-07, F-08, flow B) · **Related:**
ADR-0003 (cost layer, noise filter and structural skip), ARCHITECTURE §11 (no cloning)
**Amended:** 2026-12-15 (decision 4: the file type decides what an unread file may hold), 2026-12-24
(how decisions 2, 4 and 5 are built)

## Context

The first version reads the PR diff in one request: `GET /repos/{owner}/{repo}/pulls/{number}` with
`Accept: application/vnd.github.diff`. GitHub refuses this representation above roughly 300 files or
20 000 lines and answers `406`. That version treats it as expected: the PR is skipped with a clear comment.

The plan in ADR-0003 adds a noise filter, `ignored_paths` from `.prdrift.yml` (already
parsed by `config.py`, not applied yet) and the structural skip (F-11). All three work on diff text.
For a PR that hits `406` that text never arrives, so the planned filters cannot shrink it: the PR is
skipped whatever the filters would have removed.

This is not rare in some stacks. A typical Unity feature PR (measured on a private project,
2026-11-05) changed about 600 files and 670 000 lines (21 MB of diff), and about 98 % of the lines
were serialized assets (`.prefab`, `.anim`, `.controller`, `.meta`); the code part was about 64 `.cs`
files and 9 000 lines (~100–120k tokens), which fits a per-file check easily.

The list endpoint `GET /pulls/{number}/files` still works for such a PR: up to 3000 files, 100 per
page, and each file carries a `patch` (its own unified diff), except binary files and very large
ones, where GitHub omits it.

Filtering out assets has its own risk. In Unity, and in other asset-driven stacks, part of a feature
lives outside code: a button exists only in a prefab, a number lives in a JSON or `.asset` config. If
such files are dropped, the model sees no implementation and reports drift — a false positive, the
noise that makes teams switch AI reviewers off (ADR-0003, "noise per PR").

## Decision

1. **Until the noise filter ships (M2):** one-request diff; `406` → skip with a clear PR comment (no LLM call).
2. **With the noise filter (M3) the diff is assembled, not downloaded whole.** Order in `application/` for flow B:
   list changed files (paginated, cap 3000) → drop `ignored_paths` and the noise filter
   (`domain/diff.py`, pure function over file paths and patches) → join the per-file patches of the
   remaining files into one unified diff → structural skip and retrieval as before. The one-request
   diff stays the fast path for small PRs; the assembled path is used on `406` and whenever
   `ignored_paths` is not empty, so both paths filter the same way.
3. **No cloning on our side** (ARCHITECTURE §11). A full local `git diff` is used only where a
   checkout already exists in the client's environment: the CLI (`adapters/vcs/local_git.py`) and the
   CI mode of ADR-0005.
4. **What was not read is reported, not guessed.** Files dropped as ignored or noise, files without a
   patch and files beyond the 3000 cap are listed in the PR comment. A requirement whose evidence may
   sit in those files gets `NOT_VERIFIED` with a reason that names them, never `MISSING` or
   `CONTRADICTED`. This follows the ADR-0003 rule: low confidence means "say so", never a silent skip.
   **Amendment 2026-12-15:** "may sit" is decided by a table of file types against requirement
   categories (`domain/file_kinds.py`): an image may hold a `ui` requirement but no limit, a
   compiled program holds none, an unknown type may hold all. Asking an LLM to judge the file names
   was rejected for now: it adds seconds, a failure path and labelled data for a guess from a
   name, while the table is free and always gives the same answer.
5. **Asset-driven repositories keep their config files.** The default noise filter drops serialized
   scene and animation assets and binaries, but keeps `.json` and `.asset` (numbers and limits often
   live there); a client widens or narrows this with `ignored_paths`.

**Amendment 2026-12-24: how this is built.**

- Decision 2: after the filter the diff goes to the check whole. Retrieval starts only when the
  filtered diff is still over 200,000 characters (ADR-0025). The structural skip is not built yet.
- Decision 4: the comment names the unread files where they matter, not in every PR: under a
  requirement that became `NOT_VERIFIED`, and when no file is left to check (10 names, the rest
  counted). A file of a PR over the cap that cannot be read at the PR head counts as unread too.
- Decision 5: `ignored_paths` can only widen the filter today. Bringing back a file that a built-in
  rule drops is planned (DRIFT-92).

## Consequences

- `domain/diff.py` takes a list of changed files (path, status, patch or none), not a diff
  string; `adapters/vcs/github.py` gains the per-file patch read (the existing pagination is reused).
- New status `NOT_VERIFIED` in `domain/models.py` and in the PR comment renderer (PRD F-08).
- A new eval case: a PR whose requirement is implemented only in a filtered file must give
  `NOT_VERIFIED`, not drift.
- Cost: the assembled path makes up to 30 extra GitHub requests per PR (3000 files / 100); the
  rate limit (5000 per hour) is not a concern at prototype scale.
- Very large single code files without a patch stay unread until retrieval over a checkout exists;
  they are listed, not hidden.
- Raw asset diffs are not sent to the model and images are never read as pixels. Measured on the same
  Unity PR: of ~520 000 changed prefab lines, visible texts were 244 (~0.05 %, mostly placeholders
  filled by code); the rest were particle and animation curves, internal IDs and geometry. A
  deterministic asset change summary (PRD F-47, Later) is the path for asset-only requirements, built
  only when asset-driven clients appear.
