# Capsoryn

> Intelligence without a fixed runtime.

An open-source runtime for portable AI agents. Each agent lives in an **Agent Capsule**, a plain directory holding its task, a provider-neutral transcript, a git workspace and a hash-chained event log. Because everything is in the capsule, any machine and any model can pick the work up. The format is defined in [`capsule-spec`](https://github.com/capsoryn/capsule-spec).

**Status: release candidate for 0.1.0.** Working now:
- Run an agent in a Docker or E2B sandbox, with a checkpoint after every step.
- Pause, resume, restore to any checkpoint, and recover automatically after a crash (even `kill -9`).
- **Switch models mid-task**, compacting the context for smaller models.
- **Fork** one state onto several models, **compare** the results, and **promote** the winner.
- **Export** a capsule to a single file and **import** it on another machine.
- **Verify** the hash-chained log, and publish **receipts on Robinhood Chain**.
- A web dashboard and API, with an optional hosted mode (wallet sign-in, metered credits).

Website and docs: [capsoryn.xyz](https://capsoryn.xyz). In this repo: [quickstart](docs/quickstart.md), [architecture](docs/architecture.md), [honest limits](docs/limits.md), [security model](docs/security.md), [receipts](docs/chain.md), [bench](docs/bench.md), [smoke report](docs/smoke.md), [demo](docs/demo.md).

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
| `run NAME` / `resume NAME` | Run or continue the agent (`--sandbox docker\|e2b\|unsafe-local`, `--max-steps`). After a crash it first rolls back to the last checkpoint |
| `pause NAME` | Ask a running agent to stop after its current step |
| `checkpoints NAME` | List checkpoints (`*` marks the head) |
| `restore NAME CP` | Move back to a checkpoint. Later checkpoints stay in history |
| `switch NAME --model M` | Hand the task to another model. The next run continues with it |
| `fork NAME --from CP --models a,b,c [--run]` | One branch per model from a checkpoint, optionally run in parallel |
| `compare NAME` / `promote NAME BRANCH` | Rank branches (acceptance, cost, steps, time, diff) / adopt one |
| `export NAME -o F` / `import F [--as N]` / `inspect F` | Move a capsule as one `.capsule` file (secret scan + integrity checks) |
| `ls` / `show NAME` | List capsules / show manifest and recent events |
| `validate NAME` | Check the capsule against the spec schemas |
| `verify NAME [--onchain]` | Check the event hash chain and every checkpoint; with `--onchain`, also the published receipts |
| `anchor NAME [--checkpoint CP] --network rh-testnet --keystore K` | Publish a checkpoint's log root on Robinhood Chain |
| `serve [--hosted]` | Run the API for the dashboard ([capsoryn-web](https://github.com/capsoryn/capsoryn-web)) |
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

## Receipts on-chain

`capsoryn anchor` publishes a checkpoint's event-log root to the `ReceiptRegistry` contract ([capsoryn-contracts](https://github.com/capsoryn/capsoryn-contracts)) and records the transaction in `receipts/anchors.json`. The key comes from an encrypted Foundry keystore (you type the password) or `CAPSORYN_ANCHOR_KEY`. `capsoryn verify --onchain` reads the transaction back and checks the root and the submitter.

Network settings can be overridden with `CAPSORYN_RPC_<NET>` and `CAPSORYN_REGISTRY_<NET>` (for example `CAPSORYN_REGISTRY_RH_TESTNET`).

## Dashboard and API

```bash
pip install 'capsoryn[server]'
capsoryn serve          # 127.0.0.1:7777, for capsoryn-web
```

Your own programs can use the same API: see the [API guide](docs/api.md).

Local mode has no sign-in and serves the capsules in `CAPSORYN_HOME`. `--hosted` turns on wallet sign-in (SIWE), one folder per wallet, Docker only, a model allowlist (`--models`), a daily spend cap (`--daily-cap`) and an off-chain, non-transferable credits ledger (`capsoryn credits grant|balance`). Hosted mode on a public address needs `CAPSORYN_SESSION_SECRET`.

Model cost, sandbox seconds and storage are metered per capsule from its event log.

## What this does *not* claim

- Switching models carries over **application state** (transcript, memory, files), not a model's hidden state.
- A verified or anchored log proves the record **wasn't changed afterwards**. It doesn't prove the agent's output is correct.

## Development

```bash
pytest            # Docker tests are skipped automatically if Docker isn't running
ruff check .
```

License: Apache-2.0
