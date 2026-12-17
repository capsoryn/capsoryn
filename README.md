# Capsoryn

> Intelligence without a fixed runtime.

An open-source runtime for portable AI agents. Each agent lives in an **Agent Capsule**, a plain directory holding its task, a provider-neutral transcript, a git workspace and a hash-chained event log. Because everything is in the capsule, any machine and any model can pick the work up. The format is defined in [`capsule-spec`](https://github.com/capsoryn/capsule-spec).

**Status: pre-alpha (week 2).** Working now:
- Run an agent in a Docker sandbox.
- A checkpoint after every step.
- Pause, resume, and restore to any checkpoint.
- Automatic recovery after a crash (even `kill -9`).
- Validate the capsule and verify its event log.

Coming next: model switching, forking, export/import and on-chain anchors.

## Quickstart

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
capsoryn doctor
```

Run the bundled example with the **fake model** (scripted, offline, free):

```bash
capsoryn new demo --task examples/add-feature/task.json --script examples/add-feature/fake-script.json
capsoryn run demo          # Docker sandbox, no network
capsoryn verify demo       # hash chain intact + Merkle root
capsoryn validate demo     # conforms to capsule spec 0.1
capsoryn checkpoints demo  # one checkpoint per step
capsoryn restore demo cp-0002 && capsoryn resume demo
```

With a real model (the key comes from your environment and is never stored in the capsule):

```bash
export ANTHROPIC_API_KEY=...
capsoryn new real --task examples/add-feature/task.json --model anthropic/claude-sonnet-5-5
capsoryn run real
```

## Commands

| Command | What it does |
|---|---|
| `new NAME` | Create a capsule (`--goal` or `--task`, `--model`, `--acceptance`, `--seed DIR`) |
| `run NAME` / `resume NAME` | Run or continue the agent (`--sandbox docker\|unsafe-local`, `--max-steps`). After a crash it first rolls back to the last checkpoint |
| `pause NAME` | Ask a running agent to stop after its current step |
| `checkpoints NAME` | List checkpoints (`*` marks the head) |
| `restore NAME CP` | Move back to a checkpoint. Later checkpoints stay in history |
| `ls` / `show NAME` | List capsules / show manifest and recent events |
| `validate NAME` | Check the capsule against the spec schemas |
| `verify NAME` | Check the event hash chain |
| `doctor` / `version` | Check the environment / print versions |

Capsules live in `~/.capsoryn/capsules/` (override with `CAPSORYN_HOME`).

## Sandbox

`docker` (default) runs one container per run with no network, 1 CPU, 1 GB memory, 256 pids, all capabilities dropped, `no-new-privileges`, and only the workspace mounted. `unsafe-local` runs commands directly on your machine. Use it only for tests.

## What this does *not* claim

- Switching models carries over **application state** (transcript, memory, files), not a model's hidden state.
- A verified or anchored log proves the record **wasn't changed afterwards**. It doesn't prove the agent's output is correct.

## Development

```bash
pytest            # Docker tests are skipped automatically if Docker isn't running
ruff check .
```

License: Apache-2.0
