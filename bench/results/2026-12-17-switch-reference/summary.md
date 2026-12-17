# Model-switch bench

- Date: 2026-12-17 21:39 UTC
- Model A: `reference`; model B: `reference`; switch after 2 steps; sandbox `docker`; at most 20 steps per task

This run uses the scripted reference model: it checks that the tasks, their tests and the harness work. It says nothing about how real models do.

| Condition | Passed | Steps (median) | Tokens | Cost |
|---|---|---|---|---|
| A | 10/10 | 3 | 7,587 | $0.0000 |
| B | 10/10 | 3 | 7,587 | $0.0000 |
| A>B | 10/10 | 3 | 7,587 | $0.0000 |

| Task | A | B | A>B |
|---|---|---|---|
| slugify | pass (3) | pass (3) | pass (3) |
| roman | pass (3) | pass (3) | pass (3) |
| duration | pass (3) | pass (3) | pass (3) |
| intervals | pass (3) | pass (3) | pass (3) |
| bsearch-bug | pass (3) | pass (3) | pass (3) |
| cli-flag | pass (3) | pass (3) | pass (3) |
| lru | pass (3) | pass (3) | pass (3) |
| csv-json | pass (3) | pass (3) | pass (3) |
| isbn | pass (3) | pass (3) | pass (3) |
| rename | pass (4) | pass (4) | pass (4) |

Numbers in brackets are model steps. Raw data: `results.jsonl`.
