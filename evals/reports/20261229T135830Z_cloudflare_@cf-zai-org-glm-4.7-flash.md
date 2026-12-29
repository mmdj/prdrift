# Eval report: cloudflare, @cf/zai-org/glm-4.7-flash

- Started: 2026-12-29 13:58 UTC
- Code version: `a9ae3d7`
- Cases: 21
- Prompts: check_pr v4, extract_requirements v5
- Search model: not used
- Raw results: `evals/results/20261229T135830Z_cloudflare_@cf-zai-org-glm-4.7-flash/` (not in git)

Every share is shown as "7 of 9 = 0.78 (0.45-0.96)": the count, the share and its exact 90% interval. The true uncertainty is larger than the interval: it takes every requirement as an independent try, but many cases share one PRD and repeat its requirements. "n/a" means that there was nothing to count.

## Totals

| Level | Cases | Precision | Recall | F1 |
|---|---|---|---|---|
| extraction | 6 | 36 of 37 = 0.97 (0.88-1.00) | 36 of 37 = 0.97 (0.88-1.00) | 0.97 |
| drift | 15 | 12 of 12 = 1.00 (0.78-1.00) | 12 of 21 = 0.57 (0.37-0.76) | 0.73 |

## Extraction

- Quotes that are really in the PRD: 37 of 37 = 1.00 (0.92-1.00)
- Right `ambiguous` flags on the found requirements: 35 of 36 = 0.97 (0.87-1.00)

## Drift

A gap is a requirement the code misses or breaks. Precision: how many `MISSING` and `CONTRADICTED` answers are about a real gap. Recall: how many real gaps are reported.

- Recall on critical requirements: 1 of 1 = 1.00 (0.05-1.00)
- False alarms per PR where everything is done and nothing is added: 0.00 (0 in 1 PRs); left out for an unusable answer: 1
- Right statuses: 27 of 51 = 0.53 (0.41-0.65)
- Right yes or no on undocumented behaviour: 6 of 15 = 0.40 (0.19-0.64)

| Status | Precision | Recall | F1 |
|---|---|---|---|
| `DONE` | 16 of 23 = 0.70 (0.50-0.85) | 16 of 29 = 0.55 (0.38-0.71) | 0.62 |
| `MISSING` | 9 of 10 = 0.90 (0.61-0.99) | 8 of 12 = 0.67 (0.39-0.88) | 0.77 |
| `CONTRADICTED` | 2 of 2 = 1.00 (0.22-1.00) | 2 of 8 = 0.25 (0.05-0.60) | 0.40 |
| `NEEDS_DECISION` | 0 of 1 = 0.00 (0.00-0.95) | n/a | n/a |
| `NOT_VERIFIED` | n/a | 0 of 1 = 0.00 (0.00-0.95) | 0.00 |

Expected fewer than 5 times, so these rows prove little: `NEEDS_DECISION` (0), `NOT_VERIFIED` (1).

| Category | Precision | Recall | F1 |
|---|---|---|---|
| functional | 7 of 7 = 1.00 (0.65-1.00) | 7 of 11 = 0.64 (0.35-0.86) | 0.78 |
| limit | 3 of 3 = 1.00 (0.37-1.00) | 3 of 8 = 0.38 (0.11-0.71) | 0.55 |
| ui | 1 of 1 = 1.00 (0.05-1.00) | 1 of 1 = 1.00 (0.05-1.00) | 1.00 |
| data | 1 of 1 = 1.00 (0.05-1.00) | 1 of 1 = 1.00 (0.05-1.00) | 1.00 |

## Groups

| Group | Level | Cases | Precision | Recall | F1 |
|---|---|---|---|---|---|
| synthetic | extraction | 2 | 15 of 15 = 1.00 (0.82-1.00) | 15 of 15 = 1.00 (0.82-1.00) | 1.00 |
| synthetic | drift | 15 | 12 of 12 = 1.00 (0.78-1.00) | 12 of 21 = 0.57 (0.37-0.76) | 0.73 |
| vague_prd | extraction | 2 | 10 of 11 = 0.91 (0.64-1.00) | 10 of 11 = 0.91 (0.64-1.00) | 0.91 |
| hebrew | extraction | 2 | 11 of 11 = 1.00 (0.76-1.00) | 11 of 11 = 1.00 (0.76-1.00) | 1.00 |

## Cost and latency

| Level | Cases with calls | Tokens in / out | Total $ | Median $ | Median s | p95 s |
|---|---|---|---|---|---|---|
| extraction | 6 | 5310 / 20104 | n/a | n/a | 42.0 | 65.7 |
| drift | 15 | 19523 / 92398 | n/a | n/a | 26.9 | 205.5 |

## Cases

| Case | Group | Kind | What went wrong | Cost |
|---|---|---|---|---|
| case1 | synthetic | hand_labelled | - | 1176 + 3098 tokens, n/a, 24.4 s |
| case2 | synthetic | hand_labelled | - | 1166 + 3045 tokens, n/a, 20.6 s |
| case3 | synthetic | hand_labelled | REQ-002 DONE, expected CONTRADICTED; REQ-003 DONE, expected CONTRADICTED | 1197 + 1413 tokens, n/a, 8.4 s |
| case4 | synthetic | hand_labelled | reported as undocumented "The function calculates the sum of the prices list." | 1184 + 2070 tokens, n/a, 9.1 s |
| case5 | synthetic | hand_labelled | reported as undocumented "The function returns the sum of the input list." | 1173 + 1649 tokens, n/a, 27.3 s |
| case6 | synthetic | hand_labelled | REQ-002 DONE, expected MISSING | 1242 + 2564 tokens, n/a, 26.5 s |
| case7 | synthetic | hand_labelled | REQ-001 MISSING, expected CONTRADICTED; REQ-002 DONE, expected MISSING; REQ-003 DONE, expected CONTRADICTED; undocumented behaviour not reported | 1165 + 3618 tokens, n/a, 50.9 s |
| case8 | synthetic | hand_labelled | REQ-001 DONE, expected CONTRADICTED; REQ-002 DONE, expected MISSING | 1165 + 1859 tokens, n/a, 26.9 s |
| case9 | synthetic | hand_labelled | unusable answer: LLMResponseError | 1162 + 16000 tokens, n/a, 175.1 s |
| clinic-hebrew-add_non_requirement-1 | hebrew | add_non_requirement | - | 1033 + 5029 tokens, n/a, 65.7 s |
| clinic-hebrew-plant_requirement-1 | hebrew | plant_requirement | - | 1044 + 2887 tokens, n/a, 35.6 s |
| discount-prd-add_non_requirement-1 | synthetic | add_non_requirement | not flagged as ambiguous "The discount is never more than 50." | 829 + 2439 tokens, n/a, 17.7 s |
| discount-prd-plant_requirement-1 | synthetic | plant_requirement | - | 820 + 2860 tokens, n/a, 61.0 s |
| library-loans-drop_function-1 | synthetic | drop_function | unusable answer: LLMResponseError | 1630 + 16000 tokens, n/a, 205.5 s |
| library-loans-drop_some_parts-1 | synthetic | drop_some_parts | REQ-001 NEEDS_DECISION, expected DONE; reported as undocumented "A returned loan is marked as returned." | 1682 + 5976 tokens, n/a, 73.1 s |
| library-loans-negative_control-1 | synthetic | negative_control | unusable answer: LLMResponseError | 1719 + 16000 tokens, n/a, 188.7 s |
| shop-discounts-add_unrequested_behaviour-1 | synthetic | add_unrequested_behaviour | - | 1358 + 1662 tokens, n/a, 13.3 s |
| shop-discounts-flip_rule-1 | synthetic | flip_rule | unusable answer: LLMResponseError | 1334 + 16000 tokens, n/a, 190.2 s |
| shop-discounts-touch_unrelated_file-1 | synthetic | touch_unrelated_file | reported as undocumented "The code now documents that the carrier rounds the weight up to a full kilogram." | 1170 + 1444 tokens, n/a, 21.6 s |
| team-dashboard-add_non_requirement-1 | vague_prd | add_non_requirement | - | 792 + 3508 tokens, n/a, 35.4 s |
| team-dashboard-plant_requirement-1 | vague_prd | plant_requirement | missed "We want one page that shows the open tasks of the whole team."; extra "one page that shows the open tasks of the whole team" | 792 + 3381 tokens, n/a, 48.4 s |
