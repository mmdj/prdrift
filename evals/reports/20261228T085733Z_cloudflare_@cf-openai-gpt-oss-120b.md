# Eval report: cloudflare, @cf/openai/gpt-oss-120b

- Started: 2026-12-28 08:57 UTC
- Code version: `eac1aef`
- Cases: 21
- Prompts: check_pr v4, extract_requirements v5
- Search model: not used
- Raw results: `evals/results/20261228T085733Z_cloudflare_@cf-openai-gpt-oss-120b/` (not in git)

Every share is shown as "7 of 9 = 0.78 (0.45-0.96)": the count, the share and its exact 90% interval. The true uncertainty is larger than the interval: it takes every requirement as an independent try, but many cases share one PRD and repeat its requirements. "n/a" means that there was nothing to count.

## Totals

| Level | Cases | Precision | Recall | F1 |
|---|---|---|---|---|
| extraction | 6 | 37 of 40 = 0.93 (0.82-0.98) | 37 of 37 = 1.00 (0.92-1.00) | 0.96 |
| drift | 15 | 19 of 20 = 0.95 (0.78-1.00) | 19 of 21 = 0.90 (0.73-0.98) | 0.93 |

## Extraction

- Quotes that are really in the PRD: 40 of 40 = 1.00 (0.93-1.00)
- Right `ambiguous` flags on the found requirements: 35 of 37 = 0.95 (0.84-0.99)

## Drift

A gap is a requirement the code misses or breaks. Precision: how many `MISSING` and `CONTRADICTED` answers are about a real gap. Recall: how many real gaps are reported.

- Recall on critical requirements: 1 of 1 = 1.00 (0.05-1.00)
- False alarms per PR where everything is done and nothing is added: 2.50 (5 in 2 PRs)
- Right statuses: 48 of 51 = 0.94 (0.85-0.98)
- Right yes or no on undocumented behaviour: 6 of 15 = 0.40 (0.19-0.64)

| Status | Precision | Recall | F1 |
|---|---|---|---|
| `DONE` | 28 of 30 = 0.93 (0.80-0.99) | 28 of 29 = 0.97 (0.85-1.00) | 0.95 |
| `MISSING` | 13 of 13 = 1.00 (0.79-1.00) | 12 of 12 = 1.00 (0.78-1.00) | 1.00 |
| `CONTRADICTED` | 6 of 7 = 0.86 (0.48-0.99) | 6 of 8 = 0.75 (0.40-0.95) | 0.80 |
| `NEEDS_DECISION` | n/a | n/a | n/a |
| `NOT_VERIFIED` | 1 of 1 = 1.00 (0.05-1.00) | 1 of 1 = 1.00 (0.05-1.00) | 1.00 |

Expected fewer than 5 times, so these rows prove little: `NEEDS_DECISION` (0), `NOT_VERIFIED` (1).

| Category | Precision | Recall | F1 |
|---|---|---|---|
| functional | 10 of 11 = 0.91 (0.64-1.00) | 10 of 11 = 0.91 (0.64-1.00) | 0.91 |
| limit | 7 of 7 = 1.00 (0.65-1.00) | 7 of 8 = 0.88 (0.53-0.99) | 0.93 |
| ui | 1 of 1 = 1.00 (0.05-1.00) | 1 of 1 = 1.00 (0.05-1.00) | 1.00 |
| data | 1 of 1 = 1.00 (0.05-1.00) | 1 of 1 = 1.00 (0.05-1.00) | 1.00 |

## Groups

| Group | Level | Cases | Precision | Recall | F1 |
|---|---|---|---|---|---|
| synthetic | extraction | 2 | 15 of 15 = 1.00 (0.82-1.00) | 15 of 15 = 1.00 (0.82-1.00) | 1.00 |
| synthetic | drift | 15 | 19 of 20 = 0.95 (0.78-1.00) | 19 of 21 = 0.90 (0.73-0.98) | 0.93 |
| vague_prd | extraction | 2 | 11 of 14 = 0.79 (0.53-0.94) | 11 of 11 = 1.00 (0.76-1.00) | 0.88 |
| hebrew | extraction | 2 | 11 of 11 = 1.00 (0.76-1.00) | 11 of 11 = 1.00 (0.76-1.00) | 1.00 |

## Cost and latency

| Level | Cases with calls | Tokens in / out | Total $ | Median $ | Median s | p95 s |
|---|---|---|---|---|---|---|
| extraction | 6 | 5262 / 10121 | n/a | n/a | 21.5 | 39.2 |
| drift | 15 | 20452 / 16672 | n/a | n/a | 11.5 | 38.3 |

## Cases

| Case | Group | Kind | What went wrong | Cost |
|---|---|---|---|---|
| case1 | synthetic | hand_labelled | - | 1236 + 675 tokens, n/a, 5.2 s |
| case2 | synthetic | hand_labelled | reported as undocumented "The function returns a float for totals &gt;= 100 because of multiplication by 0.9." | 1226 + 771 tokens, n/a, 8.7 s |
| case3 | synthetic | hand_labelled | REQ-002 DONE, expected CONTRADICTED | 1257 + 1703 tokens, n/a, 11.5 s |
| case4 | synthetic | hand_labelled | - | 1244 + 874 tokens, n/a, 12.5 s |
| case5 | synthetic | hand_labelled | reported as undocumented "order\_total now has type annotations and a docstring, and the parameter name was..." | 1234 + 523 tokens, n/a, 9.0 s |
| case6 | synthetic | hand_labelled | - | 1304 + 1084 tokens, n/a, 11.5 s |
| case7 | synthetic | hand_labelled | REQ-003 DONE, expected CONTRADICTED | 1225 + 1034 tokens, n/a, 11.0 s |
| case8 | synthetic | hand_labelled | reported as undocumented "Discount is not applied for orders exactly equal to 100." | 1225 + 963 tokens, n/a, 12.7 s |
| case9 | synthetic | hand_labelled | REQ-001 CONTRADICTED, expected DONE; reported as undocumented "The function imports and uses cap\_discount from legacy.checkout, introducing an..." | 1221 + 945 tokens, n/a, 11.5 s |
| clinic-hebrew-add_non_requirement-1 | hebrew | add_non_requirement | - | 898 + 1234 tokens, n/a, 17.6 s |
| clinic-hebrew-plant_requirement-1 | hebrew | plant_requirement | - | 901 + 1819 tokens, n/a, 19.3 s |
| discount-prd-add_non_requirement-1 | synthetic | add_non_requirement | - | 887 + 1661 tokens, n/a, 29.8 s |
| discount-prd-plant_requirement-1 | synthetic | plant_requirement | wrongly flagged as ambiguous "Orders with a total of 100 or more get a 10% discount."; wrongly flagged as ambiguous "Orders under 100 get no discount." | 878 + 1897 tokens, n/a, 39.2 s |
| library-loans-drop_function-1 | synthetic | drop_function | reported as undocumented "lend\_book raises a LoanError when a reader already holds five books." | 1700 + 1820 tokens, n/a, 34.4 s |
| library-loans-drop_some_parts-1 | synthetic | drop_some_parts | reported as undocumented "New readers are automatically subscribed to the newsletter when added." | 1751 + 1711 tokens, n/a, 32.0 s |
| library-loans-negative_control-1 | synthetic | negative_control | reported as undocumented "lend\_book creates a loan entry with a due date based on LOAN\_PERIOD." | 1789 + 1953 tokens, n/a, 38.3 s |
| shop-discounts-add_unrequested_behaviour-1 | synthetic | add_unrequested_behaviour | - | 1418 + 1163 tokens, n/a, 20.6 s |
| shop-discounts-flip_rule-1 | synthetic | flip_rule | reported as undocumented "order\_discount caps the discount at 100." | 1394 + 1028 tokens, n/a, 12.5 s |
| shop-discounts-touch_unrelated_file-1 | synthetic | touch_unrelated_file | reported as undocumented "The carrier rounds the weight up to a full kilogram on its side." | 1228 + 425 tokens, n/a, 6.7 s |
| team-dashboard-add_non_requirement-1 | vague_prd | add_non_requirement | extra "Every Monday the managers ask who has too much work"; extra "we answer from three spreadsheets." | 849 + 2004 tokens, n/a, 23.8 s |
| team-dashboard-plant_requirement-1 | vague_prd | plant_requirement | extra "Every Monday the managers ask who has too much work, and we answer from three sp..." | 849 + 1506 tokens, n/a, 18.5 s |
