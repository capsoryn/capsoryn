# Capsoryn

> Intelligence without a fixed runtime.

An open-source runtime for portable AI agents. Each agent lives in an **Agent Capsule**, a plain directory holding its task, a provider-neutral transcript, a git workspace and a hash-chained event log. Because everything is in the capsule, any machine and any model can pick the work up. The format is defined in [`capsule-spec`](https://github.com/capsoryn/capsule-spec).

**Status: pre-alpha (week 3).** Working now:
- Run an agent in a Docker or E2B sandbox.
- A checkpoint after every step.
- Pause, resume, and restore to any checkpoint.
- Automatic recovery after a crash (even `kill -9`).
- **Switch models mid-task**, compacting the context automatically for smaller models.
- **Fork** one state onto several models, **compare** the results, and **promote** the winner.
- **Export** a capsule to a single file and **import** it on another machine.
- Validate the capsule and verify its event log.

Coming next: the web dashboard and on-chain anchors.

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
| `switch NAME --model M` | Hand the task to another model. The next run continues with it |
| `fork NAME --from CP --models a,b,c [--run]` | One branch per model from a checkpoint, optionally run in parallel |
| `compare NAME` / `promote NAME BRANCH` | Rank branches (acceptance, cost, steps, time, diff) / adopt one |
| `export NAME -o F` / `import F [--as N]` / `inspect F` | Move a capsule as one `.capsule` file (secret scan + integrity checks) |
| `ls` / `show NAME` | List capsules / show manifest and recent events |
| `validate NAME` | Check the capsule against the spec schemas |
| `verify NAME` | Check the event hash chain |
| `doctor` / `version` | Check the environment / print versions |

Capsules live in `~/.capsoryn/capsules/` (override with `CAPSORYN_HOME`).

## Switch, fork, move

```bash
capsoryn switch demo --model openai/gpt-5          # continue the same task on another model
capsoryn fork demo --from cp-0002 --models anthropic/claude-sonnet-5-5,openai/gpt-5 --run
capsoryn compare demo && capsoryn promote demo demo.b1
capsoryn export demo -o demo.capsule               # then on another machine:
capsoryn import demo.capsule && capsoryn resume demo
```

`scripts/migration-demo.sh` shows a full round trip to a second machine (a fresh container) and back.

Export refuses if anything in the capsule looks like a credential, including files deleted from the workspace but still in its git history. Import checks every file's hash, the spec version and the event chain.

## Sandbox

`e2b` runs commands in an [E2B](https://e2b.dev) cloud sandbox with internet access off. It needs `pip install 'capsoryn[e2b]'` and `E2B_API_KEY`. The workspace is synced up before each command and back down afterwards, so checkpoints and export work the same as with Docker.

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
