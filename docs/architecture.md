# Architecture

## A capsule is a folder

```
~/.capsoryn/capsules/demo/
  manifest.json        name, id, model, status, head checkpoint, sandbox image
  task.json            goal, success check, budget
  events.jsonl         every action, each one hash-linked to the one before
  state/
    transcript.jsonl   the conversation, in a provider-neutral format
    summary.md         written when older turns are compacted
  checkpoints/
    cp-0004.json       commit, transcript length, log range and root, usage
    cp-0004.state/     snapshot of state/ at that checkpoint
  workspace/           the agent's files: the only folder the sandbox sees
  workspace.git/       the workspace's git history, kept outside the sandbox
  receipts/
    anchors.json       on-chain receipts
```

The format is the [Agent Capsule spec](https://github.com/capsoryn/capsule-spec). Nothing outside this folder is needed to resume, except an API key and the sandbox image.

## A run, step by step

```
 lock capsule ──► recover if the last run died ──► start sandbox
        │
        ▼
 ┌─► check budgets and the pause flag
 │   build the model's view (compact if it won't fit)
 │   model call ─────────────────────────────► log model_call
 │   each tool call: run it ─────────────────► log tool_call, tool_result
 │   checkpoint: git commit ► checkpoint file ► log checkpoint ► move head
 └── until the model calls finish
        │
        ▼
 success check in the sandbox ──► log acceptance ──► log run_ended
```

**One checkpoint per step.** The write order (commit, checkpoint file, `checkpoint` event, manifest head) means a crash at any point leaves either the old head or the new one, never half of each. On the next run, `recover` compares the workspace, the transcript length and the state snapshot with the head checkpoint, and rolls back anything newer. The cost of a crash is the step that was in progress.

**The log is the source of truth.** Each event stores `sha256` over its content and the previous event's hash. Each checkpoint stores the Merkle root of the events since the previous checkpoint. Editing, deleting or reordering anything breaks `capsoryn verify`.

**Models.** Everything goes through [LiteLLM](https://github.com/BerriAI/litellm), so any provider it supports works. The transcript is stored in a neutral format and converted per call, so `switch` changes the next model call and nothing else. When a smaller model can't fit the conversation, older turns are summarised for that call; the full transcript stays in the capsule.

## Fork, compare, promote

A fork is a new capsule whose `workspace.git/` is a copy of the parent's, reset to the checkpoint's commit, with the parent's transcript up to that point. Branches run in parallel, each in its own sandbox. `compare` ranks them by success check, cost, steps, time and diff size. `promote` brings a branch's commits and state back into the parent.

## Moving a capsule

`export` writes one `.capsule` file: a zstd-compressed tar of the folder, plus a list of every file's hash. Before writing, it scans every file and every object in the git history for anything that looks like a credential, and refuses if it finds one. `import` checks every hash, the spec version and the log, resets the repository's git config, and records a `migrate` event.

## Receipts

`capsoryn anchor` sends one transaction to the `ReceiptRegistry` contract on Robinhood Chain. It emits the capsule id, the checkpoint id and the checkpoint's log root, and stores nothing. `verify --onchain` reads the transaction back, checks the event, the submitter and the root, and recomputes the root from the local log. See [On-chain receipts](chain.md).

## Server and dashboard

`capsoryn serve` (FastAPI) exposes the same operations over HTTP, plus a live event stream (server-sent events). Runs are separate `capsoryn run` processes. `capsoryn-web` (Next.js) is a client of that API. In hosted mode the server adds wallet sign-in, one capsule folder per wallet and a credits ledger; see the [security model](security.md).
