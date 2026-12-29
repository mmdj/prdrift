# Eval report: cloudflare, @cf/openai/gpt-oss-20b

- Started: 2026-12-29 14:20 UTC
- Code version: `a9ae3d7`
- Cases: 21
- Prompts: check_pr v4, extract_requirements v5
- Search model: not used
- Raw results: `evals/results/20261229T142039Z_cloudflare_@cf-openai-gpt-oss-20b/` (not in git)

Every share is shown as "7 of 9 = 0.78 (0.45-0.96)": the count, the share and its exact 90% interval. The true uncertainty is larger than the interval: it takes every requirement as an independent try, but many cases share one PRD and repeat its requirements. "n/a" means that there was nothing to count.

## Totals

| Level | Cases | Precision | Recall | F1 |
|---|---|---|---|---|
| extraction | 6 | 37 of 38 = 0.97 (0.88-1.00) | 37 of 37 = 1.00 (0.92-1.00) | 0.99 |
| drift | 15 | 18 of 20 = 0.90 (0.72-0.98) | 18 of 21 = 0.86 (0.67-0.96) | 0.88 |

## Extraction

- Quotes that are really in the PRD: 38 of 38 = 1.00 (0.92-1.00)
- Right `ambiguous` flags on the found requirements: 35 of 37 = 0.95 (0.84-0.99)

## Drift

A gap is a requirement the code misses or breaks. Precision: how many `MISSING` and `CONTRADICTED` answers are about a real gap. Recall: how many real gaps are reported.

- Recall on critical requirements: 1 of 1 = 1.00 (0.05-1.00)
- False alarms per PR where everything is done and nothing is added: 4.00 (8 in 2 PRs)
- Right statuses: 41 of 51 = 0.80 (0.69-0.89)
- Right yes or no on undocumented behaviour: 6 of 15 = 0.40 (0.19-0.64)

| Status | Precision | Recall | F1 |
|---|---|---|---|
| `DONE` | 26 of 30 = 0.87 (0.72-0.95) | 26 of 29 = 0.90 (0.75-0.97) | 0.88 |
| `MISSING` | 11 of 12 = 0.92 (0.66-1.00) | 10 of 12 = 0.83 (0.56-0.97) | 0.87 |
| `CONTRADICTED` | 4 of 8 = 0.50 (0.19-0.81) | 4 of 8 = 0.50 (0.19-0.81) | 0.50 |
| `NEEDS_DECISION` | 0 of 1 = 0.00 (0.00-0.95) | n/a | n/a |
| `NOT_VERIFIED` | n/a | 0 of 1 = 0.00 (0.00-0.95) | 0.00 |

Expected fewer than 5 times, so these rows prove little: `NEEDS_DECISION` (0), `NOT_VERIFIED` (1).

| Category | Precision | Recall | F1 |
|---|---|---|---|
| functional | 9 of 11 = 0.82 (0.53-0.97) | 9 of 11 = 0.82 (0.53-0.97) | 0.82 |
| limit | 7 of 7 = 1.00 (0.65-1.00) | 7 of 8 = 0.88 (0.53-0.99) | 0.93 |
| ui | 1 of 1 = 1.00 (0.05-1.00) | 1 of 1 = 1.00 (0.05-1.00) | 1.00 |
| data | 1 of 1 = 1.00 (0.05-1.00) | 1 of 1 = 1.00 (0.05-1.00) | 1.00 |

## Groups

| Group | Level | Cases | Precision | Recall | F1 |
|---|---|---|---|---|---|
| synthetic | extraction | 2 | 15 of 15 = 1.00 (0.82-1.00) | 15 of 15 = 1.00 (0.82-1.00) | 1.00 |
| synthetic | drift | 15 | 18 of 20 = 0.90 (0.72-0.98) | 18 of 21 = 0.86 (0.67-0.96) | 0.88 |
| vague_prd | extraction | 2 | 11 of 12 = 0.92 (0.66-1.00) | 11 of 11 = 1.00 (0.76-1.00) | 0.96 |
| hebrew | extraction | 2 | 11 of 11 = 1.00 (0.76-1.00) | 11 of 11 = 1.00 (0.76-1.00) | 1.00 |

## Cost and latency

| Level | Cases with calls | Tokens in / out | Total $ | Median $ | Median s | p95 s |
|---|---|---|---|---|---|---|
| extraction | 6 | 5262 / 11622 | n/a | n/a | 10.0 | 13.3 |
| drift | 15 | 20452 / 29351 | n/a | n/a | 8.0 | 55.3 |

## Cases

| Case | Group | Kind | What went wrong | Cost |
|---|---|---|---|---|
| case1 | synthetic | hand_labelled | reported as undocumented "The function calculates the total by summing the prices." | 1236 + 1086 tokens, n/a, 5.8 s |
| case2 | synthetic | hand_labelled | reported as undocumented "The function returns a float for discounted totals." | 1226 + 1017 tokens, n/a, 4.2 s |
| case3 | synthetic | hand_labelled | REQ-002 DONE, expected CONTRADICTED; REQ-003 DONE, expected CONTRADICTED | 1257 + 753 tokens, n/a, 3.8 s |
| case4 | synthetic | hand_labelled | reported as undocumented "The function returns the discounted total." | 1244 + 1391 tokens, n/a, 7.6 s |
| case5 | synthetic | hand_labelled | - | 1234 + 411 tokens, n/a, 1.7 s |
| case6 | synthetic | hand_labelled | REQ-002 CONTRADICTED, expected MISSING | 1304 + 1001 tokens, n/a, 7.8 s |
| case7 | synthetic | hand_labelled | REQ-001 MISSING, expected CONTRADICTED; REQ-003 DONE, expected CONTRADICTED | 1225 + 1379 tokens, n/a, 10.8 s |
| case8 | synthetic | hand_labelled | REQ-002 CONTRADICTED, expected MISSING; reported as undocumented "Orders with total exactly 100 get no discount." | 1225 + 1330 tokens, n/a, 10.2 s |
| case9 | synthetic | hand_labelled | REQ-001 CONTRADICTED, expected DONE; REQ-002 DONE, expected NOT_VERIFIED; reported as undocumented "Discount may be less than 10% due to cap\_discount." | 1221 + 1376 tokens, n/a, 8.0 s |
| clinic-hebrew-add_non_requirement-1 | hebrew | add_non_requirement | - | 898 + 1424 tokens, n/a, 8.8 s |
| clinic-hebrew-plant_requirement-1 | hebrew | plant_requirement | - | 901 + 1616 tokens, n/a, 8.0 s |
| discount-prd-add_non_requirement-1 | synthetic | add_non_requirement | not flagged as ambiguous "The discount is never more than 50." | 887 + 2138 tokens, n/a, 9.9 s |
| discount-prd-plant_requirement-1 | synthetic | plant_requirement | not flagged as ambiguous "The discount is never more than 50." | 878 + 2404 tokens, n/a, 13.3 s |
| library-loans-drop_function-1 | synthetic | drop_function | - | 1700 + 2103 tokens, n/a, 11.4 s |
| library-loans-drop_some_parts-1 | synthetic | drop_some_parts | reported as undocumented "clear\_reservations can clear all reservations for a reader." | 1751 + 6121 tokens, n/a, 55.3 s |
| library-loans-negative_control-1 | synthetic | negative_control | reported as undocumented "A loan can be marked as returned by calling return\_book, which sets is\_returned..." | 1789 + 3225 tokens, n/a, 17.7 s |
| shop-discounts-add_unrequested_behaviour-1 | synthetic | add_unrequested_behaviour | - | 1418 + 4305 tokens, n/a, 21.9 s |
| shop-discounts-flip_rule-1 | synthetic | flip_rule | REQ-001 CONTRADICTED, expected DONE; REQ-004 NEEDS_DECISION, expected DONE; reported as undocumented "Discount is capped at 100." | 1394 + 3334 tokens, n/a, 20.3 s |
| shop-discounts-touch_unrelated_file-1 | synthetic | touch_unrelated_file | reported as undocumented "The carrier rounds the weight up to a full kilogram on its side." | 1228 + 519 tokens, n/a, 3.6 s |
| team-dashboard-add_non_requirement-1 | vague_prd | add_non_requirement | - | 849 + 1958 tokens, n/a, 10.2 s |
| team-dashboard-plant_requirement-1 | vague_prd | plant_requirement | extra "we answer from three spreadsheets." | 849 + 2082 tokens, n/a, 12.6 s |
