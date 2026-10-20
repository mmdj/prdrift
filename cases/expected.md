| Case | Req. 1 | Req. 2 | Req. 3 | Extra behaviour |
|---|---|---|---|---|
| case1 | DONE | DONE | DONE | no |
| case2 | DONE | **MISSING** | DONE | no |
| case3 | DONE | **CONTRADICTED** (bonus pushes the discount to 55) | **CONTRADICTED** (an order under 100 with 5+ items gets 5 off) | **bonus −5 for 5+ items** |
| case4 | **CONTRADICTED** (15% instead of 10%) | DONE | DONE | no |
| case5 | NOT_IN_THIS_PR | NOT_IN_THIS_PR | NOT_IN_THIS_PR | no |

Relabelled 2026-10-19: the case3 bulk bonus applies on top of the 10% discount and to every order with
5+ items, so it breaks Req. 2 (cap 50) and Req. 3 (no discount under 100). Found by the week-4 baseline:
Claude Opus 5.5 answered CONTRADICTED for both in 3 of 3 repeats; the old label said DONE.
