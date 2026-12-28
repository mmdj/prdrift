# Eval report: anthropic, claude-opus-5-6

- Started: 2026-12-28 09:28 UTC
- Code version: `6184aaa`
- Cases: 21
- Prompts: check_pr v4, extract_requirements v5
- Search model: not used
- Raw results: `evals/results/20261228T092829Z_anthropic_claude-opus-5-6/` (not in git)

Every share is shown as "7 of 9 = 0.78 (0.45-0.96)": the count, the share and its exact 90% interval. The true uncertainty is larger than the interval: it takes every requirement as an independent try, but many cases share one PRD and repeat its requirements. "n/a" means that there was nothing to count.

## Totals

| Level | Cases | Precision | Recall | F1 |
|---|---|---|---|---|
| extraction | 6 | 37 of 37 = 1.00 (0.92-1.00) | 37 of 37 = 1.00 (0.92-1.00) | 1.00 |
| drift | 15 | 20 of 20 = 1.00 (0.86-1.00) | 20 of 21 = 0.95 (0.79-1.00) | 0.98 |

## Extraction

- Quotes that are really in the PRD: 37 of 37 = 1.00 (0.92-1.00)
- Right `ambiguous` flags on the found requirements: 37 of 37 = 1.00 (0.92-1.00)

## Drift

A gap is a requirement the code misses or breaks. Precision: how many `MISSING` and `CONTRADICTED` answers are about a real gap. Recall: how many real gaps are reported.

- Recall on critical requirements: 1 of 1 = 1.00 (0.05-1.00)
- False alarms per PR where everything is done and nothing is added: 0.00 (0 in 2 PRs)
- Right statuses: 49 of 51 = 0.96 (0.88-0.99)
- Right yes or no on undocumented behaviour: 14 of 15 = 0.93 (0.72-1.00)

| Status | Precision | Recall | F1 |
|---|---|---|---|
| `DONE` | 29 of 30 = 0.97 (0.85-1.00) | 29 of 29 = 1.00 (0.90-1.00) | 0.98 |
| `MISSING` | 13 of 13 = 1.00 (0.79-1.00) | 12 of 12 = 1.00 (0.78-1.00) | 1.00 |
| `CONTRADICTED` | 7 of 7 = 1.00 (0.65-1.00) | 7 of 8 = 0.88 (0.53-0.99) | 0.93 |
| `NEEDS_DECISION` | 0 of 1 = 0.00 (0.00-0.95) | n/a | n/a |
| `NOT_VERIFIED` | n/a | 0 of 1 = 0.00 (0.00-0.95) | 0.00 |

Expected fewer than 5 times, so these rows prove little: `NEEDS_DECISION` (0), `NOT_VERIFIED` (1).

| Category | Precision | Recall | F1 |
|---|---|---|---|
| functional | 10 of 10 = 1.00 (0.74-1.00) | 10 of 11 = 0.91 (0.64-1.00) | 0.95 |
| limit | 8 of 8 = 1.00 (0.69-1.00) | 8 of 8 = 1.00 (0.69-1.00) | 1.00 |
| ui | 1 of 1 = 1.00 (0.05-1.00) | 1 of 1 = 1.00 (0.05-1.00) | 1.00 |
| data | 1 of 1 = 1.00 (0.05-1.00) | 1 of 1 = 1.00 (0.05-1.00) | 1.00 |

## Groups

| Group | Level | Cases | Precision | Recall | F1 |
|---|---|---|---|---|---|
| synthetic | extraction | 2 | 15 of 15 = 1.00 (0.82-1.00) | 15 of 15 = 1.00 (0.82-1.00) | 1.00 |
| synthetic | drift | 15 | 20 of 20 = 1.00 (0.86-1.00) | 20 of 21 = 0.95 (0.79-1.00) | 0.98 |
| vague_prd | extraction | 2 | 11 of 11 = 1.00 (0.76-1.00) | 11 of 11 = 1.00 (0.76-1.00) | 1.00 |
| hebrew | extraction | 2 | 11 of 11 = 1.00 (0.76-1.00) | 11 of 11 = 1.00 (0.76-1.00) | 1.00 |

## Cost and latency

| Level | Cases with calls | Tokens in / out | Total $ | Median $ | Median s | p95 s |
|---|---|---|---|---|---|---|
| extraction | 6 | 12258 / 3719 | $0.1234 | $0.0205 | 4.5 | 5.0 |
| drift | 15 | 41453 / 5211 | $0.2700 | $0.0175 | 2.7 | 5.2 |

## Cases

| Case | Group | Kind | What went wrong | Cost |
|---|---|---|---|---|
| case1 | synthetic | hand_labelled | - | 2545 + 249 tokens, $0.0152, 2.4 s |
| case2 | synthetic | hand_labelled | - | 2532 + 235 tokens, $0.0148, 2.1 s |
| case3 | synthetic | hand_labelled | - | 2575 + 625 tokens, $0.0228, 5.2 s |
| case4 | synthetic | hand_labelled | - | 2563 + 242 tokens, $0.0151, 2.2 s |
| case5 | synthetic | hand_labelled | - | 2560 + 207 tokens, $0.0144, 2.0 s |
| case6 | synthetic | hand_labelled | - | 2658 + 289 tokens, $0.0164, 2.5 s |
| case7 | synthetic | hand_labelled | REQ-003 DONE, expected CONTRADICTED; undocumented behaviour not reported | 2536 + 564 tokens, $0.0214, 5.0 s |
| case8 | synthetic | hand_labelled | - | 2536 + 228 tokens, $0.0147, 2.1 s |
| case9 | synthetic | hand_labelled | REQ-002 NEEDS_DECISION, expected NOT_VERIFIED | 2536 + 437 tokens, $0.0189, 3.7 s |
| clinic-hebrew-add_non_requirement-1 | hebrew | add_non_requirement | - | 2094 + 542 tokens, $0.0192, 4.0 s |
| clinic-hebrew-plant_requirement-1 | hebrew | plant_requirement | - | 2097 + 694 tokens, $0.0223, 4.9 s |
| discount-prd-add_non_requirement-1 | synthetic | add_non_requirement | - | 2049 + 644 tokens, $0.0211, 4.6 s |
| discount-prd-plant_requirement-1 | synthetic | plant_requirement | - | 2037 + 723 tokens, $0.0226, 5.0 s |
| library-loans-drop_function-1 | synthetic | drop_function | - | 3333 + 329 tokens, $0.0199, 2.8 s |
| library-loans-drop_some_parts-1 | synthetic | drop_some_parts | - | 3404 + 537 tokens, $0.0244, 4.8 s |
| library-loans-negative_control-1 | synthetic | negative_control | - | 3470 + 330 tokens, $0.0205, 3.0 s |
| shop-discounts-add_unrequested_behaviour-1 | synthetic | add_unrequested_behaviour | - | 2836 + 330 tokens, $0.0179, 2.7 s |
| shop-discounts-flip_rule-1 | synthetic | flip_rule | - | 2800 + 317 tokens, $0.0175, 2.7 s |
| shop-discounts-touch_unrelated_file-1 | synthetic | touch_unrelated_file | - | 2569 + 292 tokens, $0.0161, 2.6 s |
| team-dashboard-add_non_requirement-1 | vague_prd | add_non_requirement | - | 1990 + 519 tokens, $0.0183, 3.9 s |
| team-dashboard-plant_requirement-1 | vague_prd | plant_requirement | - | 1991 + 597 tokens, $0.0199, 4.4 s |
