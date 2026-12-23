# Eval report: cloudflare, @cf/openai/gpt-oss-120b

- Started: 2026-12-23 14:51 UTC
- Code version: `9515ce2`
- Cases: 21
- Prompts: check_pr v4, extract_requirements v5
- Search model: not used
- Raw results: `evals/results/20261223T145127Z_cloudflare_@cf-openai-gpt-oss-120b/` (not in git)

Every share is shown as "7 of 9 = 0.78 (0.45-0.96)": the count, the share and its exact 90% interval. The true uncertainty is larger than the interval: it takes every requirement as an independent try, but many cases share one PRD and repeat its requirements. "n/a" means that there was nothing to count.

## Totals

| Level | Cases | Precision | Recall | F1 |
|---|---|---|---|---|
| extraction | 6 | 36 of 41 = 0.88 (0.76-0.95) | 36 of 37 = 0.97 (0.88-1.00) | 0.92 |
| drift | 15 | 18 of 19 = 0.95 (0.77-1.00) | 18 of 21 = 0.86 (0.67-0.96) | 0.90 |

## Extraction

- Quotes that are really in the PRD: 40 of 41 = 0.98 (0.89-1.00)
- Right `ambiguous` flags on the found requirements: 35 of 36 = 0.97 (0.87-1.00)

## Drift

A gap is a requirement the code misses or breaks. Precision: how many `MISSING` and `CONTRADICTED` answers are about a real gap. Recall: how many real gaps are reported.

- Recall on critical requirements: 1 of 1 = 1.00 (0.05-1.00)
- False alarms per PR where everything is done and nothing is added: 2.50 (5 in 2 PRs)
- Right statuses: 47 of 51 = 0.92 (0.83-0.97)
- Right yes or no on undocumented behaviour: 6 of 15 = 0.40 (0.19-0.64)

| Status | Precision | Recall | F1 |
|---|---|---|---|
| `DONE` | 28 of 31 = 0.90 (0.77-0.97) | 28 of 29 = 0.97 (0.85-1.00) | 0.93 |
| `MISSING` | 13 of 13 = 1.00 (0.79-1.00) | 12 of 12 = 1.00 (0.78-1.00) | 1.00 |
| `CONTRADICTED` | 5 of 6 = 0.83 (0.42-0.99) | 5 of 8 = 0.62 (0.29-0.89) | 0.71 |
| `NEEDS_DECISION` | n/a | n/a | n/a |
| `NOT_VERIFIED` | 1 of 1 = 1.00 (0.05-1.00) | 1 of 1 = 1.00 (0.05-1.00) | 1.00 |

Expected fewer than 5 times, so these rows prove little: `NEEDS_DECISION` (0), `NOT_VERIFIED` (1).

| Category | Precision | Recall | F1 |
|---|---|---|---|
| functional | 9 of 10 = 0.90 (0.61-0.99) | 9 of 11 = 0.82 (0.53-0.97) | 0.86 |
| limit | 7 of 7 = 1.00 (0.65-1.00) | 7 of 8 = 0.88 (0.53-0.99) | 0.93 |
| ui | 1 of 1 = 1.00 (0.05-1.00) | 1 of 1 = 1.00 (0.05-1.00) | 1.00 |
| data | 1 of 1 = 1.00 (0.05-1.00) | 1 of 1 = 1.00 (0.05-1.00) | 1.00 |

## Groups

| Group | Level | Cases | Precision | Recall | F1 |
|---|---|---|---|---|---|
| synthetic | extraction | 2 | 15 of 15 = 1.00 (0.82-1.00) | 15 of 15 = 1.00 (0.82-1.00) | 1.00 |
| synthetic | drift | 15 | 18 of 19 = 0.95 (0.77-1.00) | 18 of 21 = 0.86 (0.67-0.96) | 0.90 |
| vague_prd | extraction | 2 | 11 of 15 = 0.73 (0.49-0.90) | 11 of 11 = 1.00 (0.76-1.00) | 0.85 |
| hebrew | extraction | 2 | 10 of 11 = 0.91 (0.64-1.00) | 10 of 11 = 0.91 (0.64-1.00) | 0.91 |

## Cost and latency

| Level | Cases with calls | Tokens in / out | Total $ | Median $ | Median s | p95 s |
|---|---|---|---|---|---|---|
| extraction | 6 | 5262 / 10780 | n/a | n/a | 32.9 | 38.9 |
| drift | 15 | 20452 / 15361 | n/a | n/a | 15.3 | 29.8 |

## Cases

| Case | Group | Kind | What went wrong | Cost |
|---|---|---|---|---|
| case1 | synthetic | hand_labelled | reported as undocumented "The function returns the final order total after applying any discount." | 1236 + 662 tokens, n/a, 11.7 s |
| case2 | synthetic | hand_labelled | - | 1226 + 699 tokens, n/a, 12.6 s |
| case3 | synthetic | hand_labelled | REQ-002 DONE, expected CONTRADICTED; REQ-003 DONE, expected CONTRADICTED | 1257 + 721 tokens, n/a, 9.0 s |
| case4 | synthetic | hand_labelled | - | 1244 + 744 tokens, n/a, 8.7 s |
| case5 | synthetic | hand_labelled | reported as undocumented "order\_total now requires a list of floats, returns a float, and includes a docst..." | 1234 + 505 tokens, n/a, 9.3 s |
| case6 | synthetic | hand_labelled | - | 1304 + 717 tokens, n/a, 12.8 s |
| case7 | synthetic | hand_labelled | REQ-003 DONE, expected CONTRADICTED | 1225 + 1282 tokens, n/a, 23.4 s |
| case8 | synthetic | hand_labelled | reported as undocumented "Orders with a total exactly 100 receive no discount." | 1225 + 889 tokens, n/a, 15.3 s |
| case9 | synthetic | hand_labelled | REQ-001 CONTRADICTED, expected DONE; reported as undocumented "The discount amount is processed by cap\_discount, potentially altering the 10% d..." | 1221 + 1330 tokens, n/a, 22.5 s |
| clinic-hebrew-add_non_requirement-1 | hebrew | add_non_requirement | missed "המערכת שולחת למטופל תזכורת ב-SMS יום לפני התור."; extra "המערכת שולחת למטופל תזכורת ב‑SMS יום לפני התור." | 898 + 1281 tokens, n/a, 22.8 s |
| clinic-hebrew-plant_requirement-1 | hebrew | plant_requirement | - | 901 + 1754 tokens, n/a, 31.2 s |
| discount-prd-add_non_requirement-1 | synthetic | add_non_requirement | - | 887 + 2128 tokens, n/a, 38.9 s |
| discount-prd-plant_requirement-1 | synthetic | plant_requirement | wrongly flagged as ambiguous "Orders under 100 get no discount." | 878 + 2014 tokens, n/a, 34.5 s |
| library-loans-drop_function-1 | synthetic | drop_function | reported as undocumented "delete\_reader now announces a "reader\_deleted" event." | 1700 + 1551 tokens, n/a, 28.0 s |
| library-loans-drop_some_parts-1 | synthetic | drop_some_parts | reported as undocumented "lend\_book creates a loan entry with a due date based on LOAN\_PERIOD." | 1751 + 1695 tokens, n/a, 29.3 s |
| library-loans-negative_control-1 | synthetic | negative_control | reported as undocumented "lend\_book returns the created loan dictionary." | 1789 + 1695 tokens, n/a, 29.8 s |
| shop-discounts-add_unrequested_behaviour-1 | synthetic | add_unrequested_behaviour | - | 1418 + 1150 tokens, n/a, 20.4 s |
| shop-discounts-flip_rule-1 | synthetic | flip_rule | reported as undocumented "Discount is limited to a maximum of 100, which is not required." | 1394 + 1328 tokens, n/a, 24.3 s |
| shop-discounts-touch_unrelated_file-1 | synthetic | touch_unrelated_file | reported as undocumented "The carrier rounds the weight up to a full kilogram on its side." | 1228 + 393 tokens, n/a, 7.4 s |
| team-dashboard-add_non_requirement-1 | vague_prd | add_non_requirement | extra "Every Monday the managers ask who has too much work"; extra "we answer from three spreadsheets." | 849 + 1564 tokens, n/a, 27.2 s |
| team-dashboard-plant_requirement-1 | vague_prd | plant_requirement | extra "Every Monday the managers ask who has too much work,"; extra "we answer from three spreadsheets." | 849 + 2039 tokens, n/a, 38.4 s |
