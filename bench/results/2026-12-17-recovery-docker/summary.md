# Recovery bench

- Date: 2026-12-17 21:52 UTC
- Sandbox `docker`; 100 trials; random seed 4663; an uninterrupted run takes 1.8s; kill times drawn uniformly across it
- Python 3.12.3; capsoryn 0.0.1

**98/98 runs killed mid-run were recovered, completed and verified.** (2 runs finished before their kill time; 100/100 trials ended verified overall.)

| Last event before the kill | Kills | Recovered |
|---|---|---|
| tool_call | 61 | 61 |
| run_started | 18 | 18 |
| capsule_created | 11 | 11 |
| tool_result | 6 | 6 |
| checkpoint | 2 | 2 |

Median resume time: 1.9s. Raw data: `trials.csv`.
