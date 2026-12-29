# Eval report: anthropic, claude-haiku-5-5

- Started: 2026-12-29 14:10 UTC
- Code version: `a9ae3d7-dirty`
- Cases: 21
- Prompts: check_pr v4, extract_requirements v5
- Search model: not used
- Raw results: `evals/results/20261229T141054Z_anthropic_claude-haiku-5-5/` (not in git)

Every share is shown as "7 of 9 = 0.78 (0.45-0.96)": the count, the share and its exact 90% interval. The true uncertainty is larger than the interval: it takes every requirement as an independent try, but many cases share one PRD and repeat its requirements. "n/a" means that there was nothing to count.

## Totals

| Level | Cases | Precision | Recall | F1 |
|---|---|---|---|---|
| extraction | 6 | 37 of 37 = 1.00 (0.92-1.00) | 37 of 37 = 1.00 (0.92-1.00) | 1.00 |
| drift | 15 | 19 of 19 = 1.00 (0.85-1.00) | 19 of 21 = 0.90 (0.73-0.98) | 0.95 |

## Extraction

- Quotes that are really in the PRD: 37 of 37 = 1.00 (0.92-1.00)
- Right `ambiguous` flags on the found requirements: 35 of 37 = 0.95 (0.84-0.99)

## Drift

A gap is a requirement the code misses or breaks. Precision: how many `MISSING` and `CONTRADICTED` answers are about a real gap. Recall: how many real gaps are reported.

- Recall on critical requirements: 1 of 1 = 1.00 (0.05-1.00)
- False alarms per PR where everything is done and nothing is added: 0.00 (0 in 2 PRs)
- Right statuses: 48 of 51 = 0.94 (0.85-0.98)
- Right yes or no on undocumented behaviour: 14 of 15 = 0.93 (0.72-1.00)

| Status | Precision | Recall | F1 |
|---|---|---|---|
| `DONE` | 29 of 31 = 0.94 (0.81-0.99) | 29 of 29 = 1.00 (0.90-1.00) | 0.97 |
| `MISSING` | 13 of 13 = 1.00 (0.79-1.00) | 12 of 12 = 1.00 (0.78-1.00) | 1.00 |
| `CONTRADICTED` | 6 of 6 = 1.00 (0.61-1.00) | 6 of 8 = 0.75 (0.40-0.95) | 0.86 |
| `NEEDS_DECISION` | 0 of 1 = 0.00 (0.00-0.95) | n/a | n/a |
| `NOT_VERIFIED` | n/a | 0 of 1 = 0.00 (0.00-0.95) | 0.00 |

Expected fewer than 5 times, so these rows prove little: `NEEDS_DECISION` (0), `NOT_VERIFIED` (1).

| Category | Precision | Recall | F1 |
|---|---|---|---|
| functional | 10 of 10 = 1.00 (0.74-1.00) | 10 of 11 = 0.91 (0.64-1.00) | 0.95 |
| limit | 7 of 7 = 1.00 (0.65-1.00) | 7 of 8 = 0.88 (0.53-0.99) | 0.93 |
| ui | 1 of 1 = 1.00 (0.05-1.00) | 1 of 1 = 1.00 (0.05-1.00) | 1.00 |
| data | 1 of 1 = 1.00 (0.05-1.00) | 1 of 1 = 1.00 (0.05-1.00) | 1.00 |

## Groups

| Group | Level | Cases | Precision | Recall | F1 |
|---|---|---|---|---|---|
| synthetic | extraction | 2 | 15 of 15 = 1.00 (0.82-1.00) | 15 of 15 = 1.00 (0.82-1.00) | 1.00 |
| synthetic | drift | 15 | 19 of 19 = 1.00 (0.85-1.00) | 19 of 21 = 0.90 (0.73-0.98) | 0.95 |
| vague_prd | extraction | 2 | 11 of 11 = 1.00 (0.76-1.00) | 11 of 11 = 1.00 (0.76-1.00) | 1.00 |
| hebrew | extraction | 2 | 11 of 11 = 1.00 (0.76-1.00) | 11 of 11 = 1.00 (0.76-1.00) | 1.00 |

## Cost and latency

| Level | Cases with calls | Tokens in / out | Total $ | Median $ | Median s | p95 s |
|---|---|---|---|---|---|---|
| extraction | 6 | 11748 / 6116 | $0.0042 | $0.0007 | 4.5 | 5.9 |
| drift | 15 | 40118 / 10018 | $0.0090 | $0.0006 | 3.0 | 4.2 |

## Cases

| Case | Group | Kind | What went wrong | Cost |
|---|---|---|---|---|
| case1 | synthetic | hand_labelled | - | 2456 + 412 tokens, $0.0005, 2.4 s |
| case2 | synthetic | hand_labelled | - | 2443 + 578 tokens, $0.0005, 2.7 s |
| case3 | synthetic | hand_labelled | REQ-002 DONE, expected CONTRADICTED | 2486 + 785 tokens, $0.0006, 3.3 s |
| case4 | synthetic | hand_labelled | - | 2474 + 503 tokens, $0.0005, 2.2 s |
| case5 | synthetic | hand_labelled | - | 2471 + 381 tokens, $0.0004, 2.0 s |
| case6 | synthetic | hand_labelled | - | 2569 + 809 tokens, $0.0007, 3.7 s |
| case7 | synthetic | hand_labelled | REQ-003 DONE, expected CONTRADICTED; undocumented behaviour not reported | 2447 + 862 tokens, $0.0007, 4.1 s |
| case8 | synthetic | hand_labelled | - | 2447 + 562 tokens, $0.0005, 2.7 s |
| case9 | synthetic | hand_labelled | REQ-002 NEEDS_DECISION, expected NOT_VERIFIED | 2447 + 949 tokens, $0.0007, 4.2 s |
| clinic-hebrew-add_non_requirement-1 | hebrew | add_non_requirement | - | 2009 + 1028 tokens, $0.0007, 5.9 s |
| clinic-hebrew-plant_requirement-1 | hebrew | plant_requirement | - | 2012 + 1096 tokens, $0.0007, 4.5 s |
| discount-prd-add_non_requirement-1 | synthetic | add_non_requirement | not flagged as ambiguous "The discount is never more than 50." | 1964 + 985 tokens, $0.0007, 4.4 s |
| discount-prd-plant_requirement-1 | synthetic | plant_requirement | not flagged as ambiguous "The discount is never more than 50." | 1952 + 1158 tokens, $0.0008, 4.9 s |
| library-loans-drop_function-1 | synthetic | drop_function | - | 3244 + 657 tokens, $0.0007, 3.1 s |
| library-loans-drop_some_parts-1 | synthetic | drop_some_parts | - | 3315 + 940 tokens, $0.0008, 4.2 s |
| library-loans-negative_control-1 | synthetic | negative_control | - | 3381 + 745 tokens, $0.0007, 3.6 s |
| shop-discounts-add_unrequested_behaviour-1 | synthetic | add_unrequested_behaviour | - | 2747 + 715 tokens, $0.0006, 3.0 s |
| shop-discounts-flip_rule-1 | synthetic | flip_rule | - | 2711 + 602 tokens, $0.0006, 2.6 s |
| shop-discounts-touch_unrelated_file-1 | synthetic | touch_unrelated_file | - | 2480 + 518 tokens, $0.0005, 2.2 s |
| team-dashboard-add_non_requirement-1 | vague_prd | add_non_requirement | - | 1905 + 901 tokens, $0.0006, 3.8 s |
| team-dashboard-plant_requirement-1 | vague_prd | plant_requirement | - | 1906 + 948 tokens, $0.0007, 4.0 s |
