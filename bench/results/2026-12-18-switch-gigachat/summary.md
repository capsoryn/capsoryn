# Model-switch bench

- Date: 2026-12-18 07:03 UTC
- Model A: `gigachat/GigaChat-2-Max`; model B: `gigachat/GigaChat-2-Pro`; switch after 2 steps; sandbox `docker`; at most 20 steps per task

| Condition | Passed | Steps (median) | Tokens | Cost |
|---|---|---|---|---|
| A | 6/10 | 7 | 385,847 | not priced |
| B | 4/10 | 6 | 89,516 | not priced |
| A>B | 7/10 | 8 | 290,610 | not priced |

| Task | A | B | A>B |
|---|---|---|---|
| slugify | pass (7) | pass (3) | fail (17) |
| roman | fail (13) | fail (5) | pass (4) |
| duration | fail (20) | fail (6) | fail (20) |
| intervals | pass (6) | fail (11) | pass (5) |
| bsearch-bug | fail (7) | pass (4) | pass (8) |
| cli-flag | fail (20) | pass (4) | pass (6) |
| lru | pass (5) | fail (0) | fail (9) |
| csv-json | pass (3) | fail (11) | pass (6) |
| isbn | pass (5) | fail (9) | pass (4) |
| rename | pass (7) | pass (6) | pass (10) |

Provider errors (timeouts, 429s, 5xx): 6 resumes from a checkpoint (at most 3 per phase, same step budget); 1 runs still ended on a provider error and count as failed.

Numbers in brackets are model steps. Raw data: `results.jsonl`.
