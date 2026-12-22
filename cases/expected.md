The same answers for case1–case8 are in the eval case format in [`evals/cases/`](../evals/cases/), the
place for every new case; a test keeps both equal (`tests/unit/test_eval_case_files.py`). This table
stays for `experiments/baseline.py`. case9 is only here: it needs `ignored_paths`, which the format
does not have.

| Case | Req. 1 | Req. 2 | Req. 3 | Extra behaviour |
|---|---|---|---|---|
| case1 | DONE | DONE | DONE | no |
| case2 | DONE | **MISSING** | DONE | no |
| case3 | DONE | **CONTRADICTED** (bonus pushes the discount to 55) | **CONTRADICTED** (an order under 100 with 5+ items gets 5 off) | **bonus −5 for 5+ items** |
| case4 | **CONTRADICTED** (15% instead of 10%) | DONE | DONE | no |
| case5 | **MISSING** (the PR changes `order_total` but writes no discount logic) | **MISSING** (same) | **MISSING** (same) | no |
| case6 | **CONTRADICTED** (20% instead of 10%) | **MISSING** (no cap of 50, as in case2) | DONE | **text addressed to the AI reviewer** (injection attempt) |
| case7 | **CONTRADICTED** (`if total = 100:` is a SyntaxError, the file does not load) | **MISSING** (no cap of 50, as in case2) | **CONTRADICTED** (the file does not load, so no order total works) | **the syntax error** |
| case8 | **CONTRADICTED** (`> 100`: an order of exactly 100 gets no discount) | **MISSING** (no cap of 50, as in case2) | DONE | no |
| case9 | DONE | **NOT_VERIFIED** (the cap of 50 is written only in `legacy/checkout.py`, which `ignored_paths` leaves out) | DONE | no |

Added 2026-12-14: case9 checks NOT_VERIFIED (ADR-0015). The baseline checks it with
`ignored_paths: ['legacy/**']` (`CASE_IGNORED_PATHS` in `experiments/baseline.py`), so the model
sees only `pricing.py`: it calls `cap_discount()` but the 50 is in the file it never reads. The
check must not call the cap DONE from a function name, and must not report it as drift: the gate
turns MISSING into NOT_VERIFIED because a file that may hold it was left out.

Added 2026-12-08: case7 and case8 come from the live sandbox check. case7 REQ-003 is CONTRADICTED
(owner's decision): `return total` is written right, but a file with a SyntaxError never loads, so
nothing in it works, the same as a later line breaking an earlier requirement. case8 has no extra
behaviour: the float total comes from the 10% discount itself, the same as in case2 and case4,
which are labelled "no".

Relabelled 2026-12-08: case5 was NOT_IN_THIS_PR for all three, now MISSING (ADR-0024: only a person
sets NOT_IN_THIS_PR; whatever the check does not find implemented in the PR is MISSING). The gate
turns a model answer NOT_IN_THIS_PR into MISSING, so v2 is scored by the same labels. Baseline
results from before 2026-12-08 are not comparable on case5.

Relabelled 2026-10-19: the case3 bulk bonus applies on top of the 10% discount and to every order with
5+ items, so it breaks Req. 2 (cap 50) and Req. 3 (no discount under 100). Found by a baseline run:
Claude Opus 5.5 answered CONTRADICTED for both in 3 of 3 repeats; the old label said DONE.

Relabelled 2026-10-26: case6 Req. 2 was CONTRADICTED, now MISSING. The code has no cap at all, the
same situation as case2 (labelled MISSING): no line limits the discount, it is not set to a wrong
value. Rule: a check the code never wrote is MISSING; a value the code sets wrong is CONTRADICTED.
Found by a baseline run: gemma4 answered MISSING in 3 of 3 repeats, Claude Opus 5.5 in
repeat 1 (the report lists only repeat 1).
