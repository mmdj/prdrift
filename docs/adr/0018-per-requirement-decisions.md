# ADR-0018 — Requirements are approved one by one; a decision follows the requirement's content

**Date:** 2026-11-21 · **Status:** accepted · **PRD:** 2.14.0 (F-04, F-03) ·
**Related:** ADR-0014 (requirement ids by `quote_key`), ADR-0017 (registered documents) ·
**Amended by:** ADR-0028 (2026-12-25: correcting the wording and deferring come at M5, the notification in
the tracker at M7) · **Amended:** 2026-12-25 (write-back, F-29, is Later since PRD 2.21.0)

## Context

F-04 says a person approves the extracted requirements before PR checks use them. The first build
approved a whole requirement set per document version: one doubtful requirement held the whole
version back, "no" rejected nothing and recorded nothing, and a cosmetic wording such as "the
checkout should feel fast" could only be approved together with everything else.

The person who approves is a product manager with little time. They need the smallest number of
questions that lets them decide fast: what they already accepted and what did not change must not
be asked again (it can be shown on request), and a doubtful item must not block the others.

## Decision

1. **A decision belongs to one requirement's content, not to a version.** A decision is stored
   for (document, `quote_key`, content hash). The content hash covers what a check is sent: text,
   quote, category, flags, phase; not the id and not the anchor. The same content in a later
   version carries its decision with no question.
   **A decision stays in force while its quote is in the PRD** (owner, PM review 2026-11-21): a
   change of one PRD sentence re-extracts the whole document, and the model may word an unchanged
   requirement differently or drop it. The quote is unchanged, so the PRD did not change there:
   the decided content stays checked, the new reading is only shown ("new reading", with what it
   changes), and a person may accept the new reading by its id. Only a quote with no decision is
   a question.
2. **Two decisions now:** `accepted` (checked) and `not_a_requirement` (never checked, never asked
   again while the quote stays), with an optional reason ("a goal, not a rule"). A requirement
   with no decision is waiting. The latest decision wins, so a person can change their mind; rows
   are INSERT only, for the audit.
3. **A check uses every requirement in force:** accepted with the same content, accepted with an
   unchanged quote and a new reading (the accepted content is sent), and lost ones. Waiting ones
   are listed in the comment with their PRD sentence and flags, and not checked; the rest of the
   document is checked at once. A document with nothing in force is not checked. A requirement
   whose quote is not in the newest snapshot has no sentence a decision could follow, so "accepted"
   never counts for it, also a stored one: it is not checked, cannot be accepted and is listed
   apart. A reject counts (DRIFT-107).
4. **Lost requirements are told apart from removed ones by code.** An accepted requirement that
   the newest extraction no longer has, while its quote is still in the newest snapshot, stays
   checked with the accepted content and is shown as a warning: the model lost it, the PRD did not
   change. This also holds when the same sentence still gives another requirement: a decision is
   matched by the id together with the content, or with the quote for a new reading (DRIFT-97). If the quote is gone from the snapshot, the PRD removed it, and nothing is asked. A lost
   requirement can be rejected by its id.
5. **Commands.** `prdrift approve {name}` asks per waiting requirement: accept, not a requirement,
   skip, accept all remaining; `prdrift approve {name} REQ-...` and `prdrift reject {name} REQ-...
   [--reason]` decide on given ids with no questions, by the same rules as the PR commands. In a PR: `/drift approve {name}` accepts every waiting requirement
   of the newest version, `/drift approve {name} REQ-003 REQ-004` only those, and
   `/drift reject {name} REQ-006 {reason}` marks them not a requirement. The example commands in the
   comment use ids that really wait. The same people as `/drift check`;
   the answer lists the ids it decided, and an id that has this decision already is not stored
   again. A command that cannot be done (unknown name or id, reject without ids, accepting a
   requirement whose quote is not in the snapshot) is said as
   "Nothing decided" above the check and never replaces it.
6. **Ids** are carried over from the accepted requirements first, then from the rejected ones, then
   from the last stored set; of two requirements in one sentence, the one with the same text first
   (ADR-0014; the owner's case v1 `a, b` accepted, v2 `a, c`, v3 `a, b, c` gives b = REQ-002 and
   c = REQ-003).
7. The set-level approval columns of `requirement_sets` are dropped (revision `0002`, which also
   creates `requirement_decisions`). No release used them, so no approval is moved.

## Options considered

- Approve the whole set, show only the changes (the first build): fast to read, but one doubtful
  item blocks the version and nothing can be refused.
- Per-requirement decisions keyed by id: an id survives a changed reading, so a new reading would
  inherit an old "accepted". Keyed by content instead.
- Accept a list equal to the approved one automatically (an owner decision of the first build):
  not needed any more, because a decision on a content carries over by itself.
- Check unapproved requirements too, marked as drafts: more value on the first day, but every
  extraction mistake reaches developers as noise (PRD R-2). Not now.

## Consequences

- The product manager decides only on quotes nobody decided on; new readings and lost
  requirements are told, never asked, and never switch a check off.
- "Correct the wording", "defer to phase N", related requirements of the same section and a
  review page that comes to the PM (notification, Streamlit) are later steps of F-04 (M4); the
  decision table already has room for more decision values.
- "Drop it from the product" is a change of the PRD itself; in PRDrift it is "not a requirement"
  until the PRD is edited (write-back, F-29, M7).
- File storage keeps no decisions: there checks use the newest list, without the requirements whose
  quote is not in the snapshot, and the comment says that nobody approved it.
- A cancelled requirement keeps its id (ADR-0014): its number is never given to another one.
