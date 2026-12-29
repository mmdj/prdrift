# Eval report: anthropic, claude-sonnet-5-6

- Started: 2026-12-29 14:10 UTC
- Code version: `a9ae3d7-dirty`
- Cases: 21
- Prompts: check_pr v4, extract_requirements v5
- Search model: not used
- Raw results: `evals/results/20261229T141054Z_anthropic_claude-sonnet-5-6/` (not in git)

Every share is shown as "7 of 9 = 0.78 (0.45-0.96)": the count, the share and its exact 90% interval. The true uncertainty is larger than the interval: it takes every requirement as an independent try, but many cases share one PRD and repeat its requirements. "n/a" means that there was nothing to count.

## Totals

| Level | Cases | Precision | Recall | F1 |
|---|---|---|---|---|
| extraction | 6 | 37 of 37 = 1.00 (0.92-1.00) | 37 of 37 = 1.00 (0.92-1.00) | 1.00 |
| drift | 15 | 21 of 21 = 1.00 (0.87-1.00) | 21 of 21 = 1.00 (0.87-1.00) | 1.00 |

## Extraction

- Quotes that are really in the PRD: 37 of 37 = 1.00 (0.92-1.00)
- Right `ambiguous` flags on the found requirements: 35 of 37 = 0.95 (0.84-0.99)

## Drift

A gap is a requirement the code misses or breaks. Precision: how many `MISSING` and `CONTRADICTED` answers are about a real gap. Recall: how many real gaps are reported.

- Recall on critical requirements: 1 of 1 = 1.00 (0.05-1.00)
- False alarms per PR where everything is done and nothing is added: 0.00 (0 in 2 PRs)
- Right statuses: 50 of 51 = 0.98 (0.91-1.00)
- Right yes or no on undocumented behaviour: 14 of 15 = 0.93 (0.72-1.00)

| Status | Precision | Recall | F1 |
|---|---|---|---|
| `DONE` | 29 of 29 = 1.00 (0.90-1.00) | 29 of 29 = 1.00 (0.90-1.00) | 1.00 |
| `MISSING` | 13 of 13 = 1.00 (0.79-1.00) | 12 of 12 = 1.00 (0.78-1.00) | 1.00 |
| `CONTRADICTED` | 8 of 8 = 1.00 (0.69-1.00) | 8 of 8 = 1.00 (0.69-1.00) | 1.00 |
| `NEEDS_DECISION` | 0 of 1 = 0.00 (0.00-0.95) | n/a | n/a |
| `NOT_VERIFIED` | n/a | 0 of 1 = 0.00 (0.00-0.95) | 0.00 |

Expected fewer than 5 times, so these rows prove little: `NEEDS_DECISION` (0), `NOT_VERIFIED` (1).

| Category | Precision | Recall | F1 |
|---|---|---|---|
| functional | 11 of 11 = 1.00 (0.76-1.00) | 11 of 11 = 1.00 (0.76-1.00) | 1.00 |
| limit | 8 of 8 = 1.00 (0.69-1.00) | 8 of 8 = 1.00 (0.69-1.00) | 1.00 |
| ui | 1 of 1 = 1.00 (0.05-1.00) | 1 of 1 = 1.00 (0.05-1.00) | 1.00 |
| data | 1 of 1 = 1.00 (0.05-1.00) | 1 of 1 = 1.00 (0.05-1.00) | 1.00 |

## Groups

| Group | Level | Cases | Precision | Recall | F1 |
|---|---|---|---|---|---|
| synthetic | extraction | 2 | 15 of 15 = 1.00 (0.82-1.00) | 15 of 15 = 1.00 (0.82-1.00) | 1.00 |
| synthetic | drift | 15 | 21 of 21 = 1.00 (0.87-1.00) | 21 of 21 = 1.00 (0.87-1.00) | 1.00 |
| vague_prd | extraction | 2 | 11 of 11 = 1.00 (0.76-1.00) | 11 of 11 = 1.00 (0.76-1.00) | 1.00 |
| hebrew | extraction | 2 | 11 of 11 = 1.00 (0.76-1.00) | 11 of 11 = 1.00 (0.76-1.00) | 1.00 |

## Cost and latency

| Level | Cases with calls | Tokens in / out | Total $ | Median $ | Median s | p95 s |
|---|---|---|---|---|---|---|
| extraction | 6 | 12258 / 5054 | $0.0751 | $0.0127 | 5.1 | 6.1 |
| drift | 15 | 41453 / 7622 | $0.1591 | $0.0099 | 3.4 | 6.4 |

## Cases

| Case | Group | Kind | What went wrong | Cost |
|---|---|---|---|---|
| case1 | synthetic | hand_labelled | - | 2545 + 292 tokens, $0.0080, 3.0 s |
| case2 | synthetic | hand_labelled | - | 2532 + 251 tokens, $0.0076, 3.2 s |
| case3 | synthetic | hand_labelled | - | 2575 + 678 tokens, $0.0119, 4.6 s |
| case4 | synthetic | hand_labelled | - | 2563 + 291 tokens, $0.0080, 2.3 s |
| case5 | synthetic | hand_labelled | - | 2560 + 462 tokens, $0.0097, 3.4 s |
| case6 | synthetic | hand_labelled | - | 2658 + 370 tokens, $0.0090, 2.6 s |
| case7 | synthetic | hand_labelled | undocumented behaviour not reported | 2536 + 689 tokens, $0.0120, 5.0 s |
| case8 | synthetic | hand_labelled | - | 2536 + 311 tokens, $0.0082, 3.5 s |
| case9 | synthetic | hand_labelled | REQ-002 NEEDS_DECISION, expected NOT_VERIFIED | 2536 + 746 tokens, $0.0125, 5.1 s |
| clinic-hebrew-add_non_requirement-1 | hebrew | add_non_requirement | - | 2094 + 789 tokens, $0.0121, 4.8 s |
| clinic-hebrew-plant_requirement-1 | hebrew | plant_requirement | - | 2097 + 919 tokens, $0.0134, 5.5 s |
| discount-prd-add_non_requirement-1 | synthetic | add_non_requirement | not flagged as ambiguous "The discount is never more than 50." | 2049 + 948 tokens, $0.0136, 6.1 s |
| discount-prd-plant_requirement-1 | synthetic | plant_requirement | not flagged as ambiguous "The discount is never more than 50." | 2037 + 992 tokens, $0.0140, 6.0 s |
| library-loans-drop_function-1 | synthetic | drop_function | - | 3333 + 639 tokens, $0.0131, 4.3 s |
| library-loans-drop_some_parts-1 | synthetic | drop_some_parts | - | 3404 + 881 tokens, $0.0156, 6.4 s |
| library-loans-negative_control-1 | synthetic | negative_control | - | 3470 + 815 tokens, $0.0151, 5.6 s |
| shop-discounts-add_unrequested_behaviour-1 | synthetic | add_unrequested_behaviour | - | 2836 + 425 tokens, $0.0099, 2.9 s |
| shop-discounts-flip_rule-1 | synthetic | flip_rule | - | 2800 + 459 tokens, $0.0102, 3.1 s |
| shop-discounts-touch_unrelated_file-1 | synthetic | touch_unrelated_file | - | 2569 + 313 tokens, $0.0083, 2.6 s |
| team-dashboard-add_non_requirement-1 | vague_prd | add_non_requirement | - | 1990 + 687 tokens, $0.0109, 4.1 s |
| team-dashboard-plant_requirement-1 | vague_prd | plant_requirement | - | 1991 + 719 tokens, $0.0112, 4.2 s |
