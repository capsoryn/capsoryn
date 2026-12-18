# Changelog

## 0.1.0 (unreleased)

The first public release. Capsule spec 0.1.

### Security
- `capsoryn serve` in local mode answers only requests addressed to localhost, checked on `Host`, `X-Forwarded-Host` and `Origin`. Earlier builds checked none of them, so a malicious web page open in your browser could reach the API on your computer (DNS rebinding) and start agents, including ones that run commands outside a sandbox. If you run an earlier build, update it. `--allow-host` adds a name you trust. Hosted mode has a sign-in and wasn't open to this.
- The workspace's git repository lives in `workspace.git/`, outside the folder the sandbox can see, and every git command the runtime runs disables hooks, `fsmonitor`, signing, user/system config and network protocols. Earlier builds kept it at `workspace/.git`, where code in the sandbox could plant a hook that ran on the host at the next checkpoint. Old capsules are moved and cleaned automatically; imports always reset the repository's config.
- GigaChat logins and calls verify TLS against the pinned Russian Trusted Root CA, instead of LiteLLM's unverified login. `GIGACHAT_CREDENTIALS` and HTTP basic-auth strings are scrubbed like other keys.
- `read_file` and `write_file` open paths component by component without following symlinks, so a symlink swapped in from the sandbox can't send them outside the workspace.

### Run
- `capsoryn new / run / resume / pause` with a scripted `fake` model for free, repeatable runs, or any LiteLLM model.
- One checkpoint per step: a git commit of the workspace, the transcript length, a snapshot of agent state and a log root.
- Crash recovery: a run killed at any point resumes from the last checkpoint. Stale git lock files and orphaned containers are cleaned up.
- If the sandbox itself dies mid-run, the run stops as `paused`, and `resume` redoes the unfinished step in a new sandbox.
- A run killed after it logged its end no longer runs again on resume (the log decides the status).
- Budgets per capsule (steps, tokens, USD, wall time) and per run (`CAPSORYN_RUN_MAX_USD`).
- GigaChat sometimes garbles a Python file it writes: wrapped in a string literal or a code fence, or escaped several times. The runtime recovers the file, and keeps a repair only if the result is valid Python.
- File tools accept `/workspace/...` paths, the name the sandbox itself uses. They used to be refused.
- Clearer agent instructions: save files before running them, where tests go, and never change a test just to make it pass.
- Context compaction when the transcript outgrows the model's window.

### Move between models and machines
- `switch` hands the task to another model. It refuses models whose provider key isn't set and leaves the capsule unchanged.
- `fork --from CP --models a,b,c [--run]`, then `compare` and `promote`.
- `export / import / inspect`: one `.capsule` file with per-file hashes. Export refuses anything that looks like a credential, including in git history. Import checks hashes, the spec version and the log.

### Sandboxes
- Docker (default): no network, 1 CPU, 1 GB, 256 processes, all capabilities dropped, `no-new-privileges`.
- E2B cloud sandbox (optional extra), with internet access off.

### Verify
- Hash-chained event log with a Merkle root per checkpoint (`capsoryn verify`).
- On-chain receipts: `capsoryn anchor` publishes a checkpoint's root to `ReceiptRegistry` on Robinhood Chain. `verify --onchain` reads it back and catches even a history rewritten with every hash recomputed.
- `rh-mainnet` points at the mainnet registry, `0x2a125dD8bE1FCA55ba5cfAf2BFAc815Afe1D9430`.
- Testnet registry: `0x07b3205dC7f1aC7C7fa8492445d9544B6553c2Cb` (chain 46630).

### Hosted mode
- Sign in with email or a wallet through Privy (`--privy-app-id`), as an alternative to Sign-In with Ethereum.
- A run queue, and daily limits per account, per run and for the whole server.
- `CAPSORYN_PRICES` sets prices for models LiteLLM can't price, so USD budgets work for them.
- Capsules can be deleted from the dashboard.
- Fixed: runs going at the same time could each spend an account's whole balance, and a run cut off by a restart was never charged.
- Fixed: a command that printed a lot used the same amount of the server's memory several times over, and a named pipe in the workspace hung a run forever.
- The sandbox's system files are read-only, and it gets no swap beyond its memory limit.

### Dashboard and API
- `capsoryn serve`: REST and live event stream for `capsoryn-web`. The stream carries on when a capsule moves away and comes back.
- Hosted mode: wallet sign-in (SIWE), one folder per wallet, Docker only, a model allowlist and a daily cap. Credits are off-chain and non-transferable, and charges round up.
