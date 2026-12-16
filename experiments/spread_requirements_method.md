# Spread requirements in large PRs: find one piece, assemble the solution (method)

Status: proposal (2026-12-12), not built. Related: PRD F-10 (retrieval), ADR-0015 (large PR diff
assembly), ADR-0024 (only a person sets NOT_IN_THIS_PR), `retrieval_gate_method.md` section 7.

## 1. The problem, measured

A requirement is often implemented in several places of one PR: "a user can save, show and delete a
card" touches a storage function, an API handler and a UI handler. Retrieval ranks chunks by
similarity to the requirement, so it finds the piece whose words are closest and misses the pieces
that do the same job in other words (a helper, a call site, a config line).

Measured on held-out set (b) (slova repository, 74 chunks, 12 multi-chunk requirements), dense
search, header format, keyword queries; "all parts" = every implementing chunk is among the
candidates given to the model:

| Candidates (k) | voyage-4 all parts, en / he | bge-m3 | Qwen3 | at least one part (voyage-4) |
|---|---|---|---|---|
| 5 | 5 / 4 of 12 | 2 / 2 | 4 / 4 | 12 / 11 |
| 10 | 6 / 7 | 5 / 5 | 6 / 6 | |
| 20 | 10 / 10 | 10 / 9 | 9 / 9 | |
| 30 | 12 / 12 | 12 / 12 | 10 / 10 | |

Dev pairs (8 multi-chunk requirements): 5 of 8 at k = 5, 7 of 8 at k = 20-30 (voyage-4).

So retrieval nearly always finds one piece, but rarely all of them. With some parts missing, the
check model sees half a solution and may answer "partly done" for finished work: a false alarm,
the noise that makes teams switch a reviewer off. Raising k works, but blindly: it pays for
20-30 chunks on every requirement, most of them unrelated, and the model's accuracy with that many
chunks was measured on 2026-12-16 (`--chunks-shown 20`, dev pairs): no worse than with 5 within the
rule's limit, so the gate chose k = 20 (ADR-0025).

The idea of this method: **use the first piece found as an entry point, and follow the code's own
links from it**, instead of hoping that similarity finds every piece.

## 2. What the product has at check time (only that may be used)

- The changed files at the head commit, cut into chunks (functions, methods, classes; tree-sitter,
  any language), with the changed chunks marked (`application/pull_request_chunks.py`). A chunk
  is a whole function, so finding one changed line already gives the whole function.
- The unchanged chunks of those changed files (same read, no extra cost).
- Unchanged files: not read today (no cloning, ARCHITECTURE section 11); one file costs one GitHub
  contents request, so they can be read only one by one and with a cap.
- The approved requirement list (F-04), extracted once per document version.

Nothing here may use an answer key, the eval sets or knowledge of which chunks are right.

## 3. The method, step by step

**Step 1: split each requirement into claims, once.** At extraction (or approval) time an LLM
splits a requirement into atomic claims: "save, show and delete" becomes three claims. Claims are
stored with the approved requirement, so a PR check pays nothing for them; the person who approves
the list sees them too. A one-claim requirement stays as it is.

**Step 2: seeds.** For every claim, search the changed chunks (dense, with the k the gate chooses)
and add exact matches of names: words of the claim and its keywords that are identifiers in the
PR (a new field, function, route or config key). The union over claims is the seed set.

**Step 3: expand from the seeds over a link graph of the PR.** The graph is built in code from the
chunks, with no model:
- calls and references: chunk A uses a name that chunk B defines (`delete_card` defined in B,
  called in A);
- shared new names: an identifier or string literal that appears on added lines of both chunks
  (a new field `review_due` in the model, the serializer and the UI; a route string `/cards/{id}`
  in the JavaScript client and in the Python handler, which links two languages);
- siblings: changed methods of the same class, changed functions of the same file.

Expansion rules:
- **Changed chunks:** up to 2 hops from a seed. They are candidate parts: what the PR did.
- **Unchanged chunks:** 1 hop, as context only, and only when they reference a name the PR
  changed or are called by a changed chunk (the PR changes a default that unchanged code reads;
  the PR adds a button that calls an existing `delete_card`). Unchanged code shows how the change
  works; it is never quoted as what the PR implemented (DONE needs evidence on changed lines, as
  today). Unchanged chunks of changed files are free; other files are read only for names the
  graph cannot resolve, at most a few per requirement.
- **Hubs are not followed:** a chunk referenced by more than a set number of others (a logger, a
  config getter) adds noise, not meaning.

So the answer to "only in the diff?": the parts of the solution come only from the diff; the
code around it is read as context, one step, with a cap.

**Step 4: build the bundle under a token budget.** The model gets one bundle per requirement:
seeds first, then linked chunks by hop distance and similarity, until the budget is used. The
bundle is ordered by flow (caller before callee) and each link is written next to the code
("`handle_delete` calls `delete_card`"), so the model reads one solution, not a heap of pieces.

**Step 5: judge per claim, search again before a gap.** The check model answers per claim:
covered (with a verbatim quote from changed lines, checked by code as today) or not. A requirement
is DONE only when every claim is covered. For an uncovered claim, one more round runs before any
MISSING: the model names what the missing piece would look like (names, strings), the code
searches the changed chunks for them (exact names, then dense), and the new chunks join the
bundle. Still uncovered -> MISSING with a reason that says where it looked (ADR-0024); evidence
that may sit in filtered files -> NOT_VERIFIED (ADR-0015).

## 4. How it is measured

**Metric 1, assembly:** the share of multi-chunk requirements whose every part is in the bundle.
**Always at an equal token budget:** a method that sends more tokens wins trivially, so every
comparison fixes the budget (the tokens of k = 5, 10 and 20 plain chunks) and asks which method
fills it with the right code.

**Metric 2, end to end:** the check model's status per requirement and per claim on the same
bundles, against the answer key: DONE found, false "partly done" and false MISSING on finished
work, real gaps caught (the judge's numbers a_hit, a_miss, d_neg, per claim).

**Metric 3, cost:** tokens per requirement and seconds per PR (the 5-minute PR limit, NFR-2).

**Ladder (each step on top of the previous, same budget):** plain top-k -> + claims (step 1) ->
+ name matches (step 2) -> + graph expansion (step 3) -> + flow order and link notes (step 4) ->
+ second search round (step 5). A step that does not help at equal budget is dropped.

**Data, built and frozen before any run:**
- Dev set: large PRs made from this repository's own history. A range of commits of several
  cards is squashed into one diff (a few hundred changed chunks), so each card's changes sit among
  other cards' changes, as in a real large PR. Requirements are the cards' "Done when" lines; the
  answer key maps each line to the functions its commits changed, written from the code before
  any method runs.
- Held-out set: the same build from another repository's history (the slova project, JavaScript),
  frozen and used only to confirm.
- Why not SWE-bench: its patches change 1-3 functions, too few to need assembly, and its code is
  the base commit before the fix (`retrieval_gate_method.md` section 7).
- Multi-chunk requirements must be many enough to read: at least 40 across the sets, or every
  number carries its exact 90% interval and is read as a signal.

**Written before the runs:** success = all parts in the bundle for at least 0.9 of multi-chunk
requirements at the token budget of k = 10, with false "partly done" no higher than plain k = 20,
in both languages.

## 5. Why it fits production

- Steps 2-4 are code over the PR's own chunks: no model, no money, the same in the free and the
  paid mode; the client's code goes nowhere new (only the GitHub reads it already needs).
- Step 1 runs once per requirement, not per PR, and its claims are approved by a person.
- Step 5 adds a model call only for an uncovered claim, which today becomes a possible false
  MISSING anyway.
- Weak spots, tested on purpose in the sets: calls by string or reflection, dependency injection
  and events (shared-name links cover part of it), generated code, and requirements met only by
  configuration.

## 6. Next steps

1. Card DRIFT-90 (created 2026-12-12, after DRIFT-49 Part 2, which wires plain retrieval into
   the PR check); its parts follow steps 2-4 below.
2. Build the dev set (history squashes + answer key), freeze it, then the held-out set.
3. Run the ladder offline on cached vectors (no new embedding for steps 2-5 on the dev set).
4. When a step passes: an ADR for the assembly, then the product code.
