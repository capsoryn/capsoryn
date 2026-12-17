# Bench

Two small benchmarks, with their raw data in [`bench/results/`](../bench/results/).

## Recovery

```bash
python bench/recovery.py --trials 100 --sandbox docker --out bench-results/recovery
```

Each trial starts a run with a scripted model, kills the whole process group with `kill -9` at a random moment across the run, then resumes. A trial counts as recovered when the capsule ends `completed`, its success check passed exactly once, and `verify` passes. Steps mix fast file writes, sleeps and a 200-file write, so kills land during commits too.

## Model switch

```bash
python bench/switch_bench.py --model-a anthropic/claude-sonnet-5-5 --model-b openai/gpt-5
```

Ten small coding tasks (`bench/tasks.py`), each run three ways: model A alone, model B alone, and model A for two steps and then model B (`switch`, then `resume`). It reports how many tasks pass in each condition, with steps, tokens and cost, plus a raw JSONL line per run.

Each task comes with a test file. The success check first compares the test file's hash with one stored in the task definition (which the agent can't change), so an agent that edits the tests to pass fails. Every task's test fails on the starting files and passes with the reference solution.

`--model-a reference --model-b reference` runs the scripted reference solutions instead of real models. That checks the tasks and the harness; it says nothing about real models.

## Results

| Run | Summary | Raw |
|---|---|---|
| Recovery, Docker, 100 kills (2026-12-17) | [summary](../bench/results/2026-12-17-recovery-docker/summary.md) | [trials.csv](../bench/results/2026-12-17-recovery-docker/trials.csv) |
| Model switch, reference self-test (2026-12-17) | [summary](../bench/results/2026-12-17-switch-reference/summary.md) | [results.jsonl](../bench/results/2026-12-17-switch-reference/results.jsonl) |
| Model switch, real models | not run yet: needs API keys | |
