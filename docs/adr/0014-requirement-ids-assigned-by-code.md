# ADR-0014 — Requirement IDs are assigned by code; identity by quote hash

**Date:** 2026-10-23 · **Status:** accepted · **PRD:** 2.7.0 (F-03, glossary) · **Review:** architecture
review 2026-10-08, finding 1

## Context

Until week 4 the extraction prompt told the model to number requirements: "Number requirements
`REQ-001`, `REQ-002`, ... in document order" (`prompts/extract_requirements/v1.md`–`v4.md`, rule 5).
The model reads the document from scratch on every call and does not know the numbers it gave last
time, so an ID is only a position in today's list:

- one new requirement at the top of the source PRD shifts every ID below it;
- a new prompt version or another model can split or merge one requirement and shift the rest;
- the eval matched model output to expected phrases partly through these IDs.

Nothing stores IDs yet, so the damage is invisible today. From week 6 IDs appear in the PR comment
and the approval command, from week 7 statuses are stored per ID in Postgres, and at week 14 the PRD
version diff (F-24) compares requirement sets. A drifting ID would move an approval or a `DONE`
status to another requirement.

The owner proposed numbering with gaps (`REQ-0010`, `REQ-0020`, insert `REQ-0015`). Gaps fix the
display order of inserted requirements, but not identity: if the model still numbers from scratch,
it gives `0010, 0020, ...` again; to keep yesterday's numbers someone must first recognise that
today's requirement is yesterday's one. Once that matching exists, gaps add only a cosmetic order,
and they run out (nothing fits between `0010` and `0011`).

## Decision

1. **The model returns no ID.** The extraction schema (`ExtractedRequirement`) drops `req_id`; the
   prompt drops the numbering rule (new prompt version). This also saves output tokens.
2. **Code assigns the display ID** after validation and grounding: `REQ-001`, `REQ-002`, ... in
   document order for the first version of a document.
3. **Identity across runs is the quote, not the number.** Each requirement gets
   `quote_key = sha256(normalised quote)`. The key and the quote check in `domain/grounding.py` use
   one shared normalisation (`normalise_quote()` in `domain/requirements.py`): whitespace, letter
   case, typography (quotes, dashes, ё) and paired Markdown emphasis or code marks (`**text**`,
   `__text__`, `*text*`, `_text_`, `` `text` ``) are folded, so a cosmetic re-render or a bold
   word in the document does not create a new requirement. A single `*` or `_` and a mark inside a
   word stay (`max_discount`, `2*x`); punctuation stays too (`-5%` and `5%` differ). A marked text
   is at most 300 characters long, so marks without a pair (`_id` in a technical PRD) keep the
   check fast. A neutralised closing tag (`<\/document>`, written by `neutralise_closing_tag()` into
   the prompt, PRD F-17) folds back to `</document>`, so a quote copied from the prompt keeps its
   grounding and its key.
4. **IDs are a plain counter: never reused, never renumbered.** When a new version of a document is
   ingested, a requirement whose `quote_key` matches the previous approved set keeps its ID; a new
   requirement gets the next free number (`max + 1`), even if it stands at the top of the document;
   a removed requirement's ID is never given to another one. Display order comes from the position in
   the document, not from the number. This is how Jira, DOORS and Jama treat IDs.
5. **The eval matches by quote**, not by ID.

## Consequences

- Week 5: points 1, 2, 3 and 5 land in code (`domain/requirements.py` per ARCHITECTURE §4,
  `ExtractedRequirement` in `domain/models.py`, a new extraction prompt version, the eval). The
  `REQ-\d{3}` pattern stays.
- Point 4 (carry IDs over from the previous version) needs to know that two snapshots belong to the
  same document (review finding 6: `Snapshot` has no document identity yet). It lands with
  `document_id` and the Postgres tables in week 7; until then every snapshot is numbered from
  `REQ-001`, which is correct for one version.
- Limitation: if the PM rewrites a quote, its hash changes, and the requirement reads as "removed +
  added" with a new number. Matching by meaning for edited requirements belongs to the PRD version
  diff (F-24, week 14), which can then keep the old ID and mark the requirement "changed".
- The cache key already contains the prompt version, so the new prompt re-extracts once per
  document; old cached files stay valid for their own prompt version. `quote_key` is computed again
  from the quote whenever stored requirements are loaded, so files without it (prompts v1–v4) and
  files saved before a normalisation change need no new LLM call.
- Done 2026-10-24: `ExtractedRequirement`, `domain/requirements.py`, prompt `extract_requirements/v5`
  (v3 without the numbering rule), eval matching by normalised quote.
- Done 2026-11-19 (point 4): `carry_over_requirement_ids()` in `domain/requirements.py`, called by
  `PostgresSnapshotStore` inside the save transaction, with the document row locked
  (`SELECT ... FOR UPDATE`). Two details differ from the text above, both on purpose:
  - until sets are approved, ids are carried over from the document's **last stored** set, not
    the last approved one; approval switches it to the last approved set;
  - the next free number is the larger of `source_documents.next_requirement_number` and the
    highest number in any set of the document plus one, so sets stored before the counter was
    kept (counter still 1) never get a number twice.
  Two requirements with one quote (one sentence, two obligations) take the old ids in document
  order. The file storage knows no document across versions, so there every extraction is still
  numbered from `REQ-001`. The exact check cache now has the requirement list in its key: the
  same PRD text can carry other ids in another storage.
- Done 2026-11-21 (with approval, F-04, ADR-0018): ids are carried over from the **accepted**
  requirements of the document first, then from its last stored set for the requirements nobody
  has decided yet (`choose_previous_requirements()` in `domain/requirements.py`); with nothing
  accepted, the last stored set alone, as before. Example: v1 `a, b` (REQ-001, REQ-002) accepted,
  v2 `a, c` (c = REQ-003) not decided, v3 `a, b, c` → b keeps REQ-002 from the accepted list and c
  keeps REQ-003 from v2. The last stored set alone gave b a new number, although the list people
  accepted calls it REQ-002 (owner decision 2026-11-20). An id follows one `quote_key`, so the two
  lists never give one id to two requirements; each id is taken once.
- Done 2026-12-23 (DRIFT-97): two requirements with one quote take their old ids **by text first**, and
  only new readings take the ids that are left, in order. By order alone, the id moved to the other
  rule when the model dropped the first of the two. Rejected requirements keep their ids too, after
  the accepted ones, so a new reading of one is recognised. `choose_previous_requirements()` is gone:
  `carry_over_requirement_ids()` itself gives each id once.
