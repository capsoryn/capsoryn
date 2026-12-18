# Security model

Capsoryn runs code that a model writes. The design assumes that code is hostile.

## What the sandbox does

The default Docker sandbox runs each command with:

- no network (`--network none`), and no allowlist,
- 1 CPU, 1 GB of memory with no swap on top, 256 processes, a 256 MB `/tmp`,
- all Linux capabilities dropped and `no-new-privileges`,
- a read-only system: only `workspace/` and `/tmp` can be written, and only `workspace/` is mounted,
- a per-command time limit (120 s by default; commands are killed, not asked to stop).

The runtime keeps only the first and last 10 KB of a command's output, however much it prints. Set `CAPSORYN_DOCKER_RUNTIME=runsc` to run the sandbox under [gVisor](https://gvisor.dev), and `CAPSORYN_CAPSULE_MAX_MB` to stop a run whose files grow past a limit.

The [smoke run](smoke.md) checks that a fork bomb, a 3 GB allocation, an infinite loop and an outbound request are all contained.

`e2b` runs commands in an E2B cloud VM with internet access off. `unsafe-local` runs commands on your machine with no isolation; it exists for tests.

## What crosses from the sandbox to the host

Code in the sandbox can change any file in `workspace/` at any time, including from a background process. The runtime treats that folder as hostile input:

- **The git repository is not in the workspace.** It lives in `workspace.git/`, which the sandbox can't see. Every git command the runtime runs uses that repository explicitly, ignores system and user git config, and disables hooks, `fsmonitor`, signing and network protocols. A `.git` folder the agent creates in the workspace is just data. (Before 0.1.0 the repository was inside the workspace, and a hook planted from the sandbox ran on the host at the next checkpoint. Capsules in that layout are moved and cleaned automatically.)
- **File tools never follow symlinks.** `read_file` and `write_file` run on the host. They open each path component relative to the previous one with `O_NOFOLLOW`, so a symlink swapped in at any moment makes the call fail instead of reaching outside the workspace.
- **A lost sandbox stops the run.** If the container dies mid-step, the run stops as `paused` instead of treating the error as tool output, and `resume` redoes the step in a new sandbox.

## Secrets

- API keys come from environment variables. They are never passed into the sandbox and never written to a capsule; the manifest lists only provider names.
- Errors are scrubbed of key-shaped strings and of the values of key variables before they are logged.
- `export` refuses if any file, or any object in the workspace's git history, looks like a credential or contains the value of a key variable. There is no flag to override this.
- Variables whose names contain KEY, TOKEN, SECRET, PASSWORD or CREDENTIAL count as key variables.
- GigaChat calls verify Sber's certificate against the Russian Trusted Root CA, which ships with the runtime and whose fingerprint is pinned in the code. LiteLLM's own GigaChat login skips that check; the runtime turns it back on, and refuses to log in if it can't. Other providers use the normal system trust store.
- The anchoring key comes from an encrypted Foundry keystore (you type the password) or `CAPSORYN_ANCHOR_KEY`. It never touches a capsule.

## Importing a capsule from someone else

An import checks every file's hash, the spec version and the event log, then replaces the repository's git config with a minimal one and removes hooks, attribute files and object alternates. Running the imported capsule runs its agent's commands, so run it in a sandbox, never `unsafe-local`.

## Local mode

`capsoryn serve` has no sign-in: whoever can reach it can run agents and commands on your computer. It listens on `127.0.0.1` and refuses any request whose `Host`, `X-Forwarded-Host` or `Origin` names anything but localhost, so a web page open in your browser can't use it. `--allow-host NAME` adds a name; only add one that you control. It does not protect you from other programs or people on the same computer.

## Hosted mode

`capsoryn serve --hosted` adds:

- Sign-in, one of:
  - Privy (`--privy-app-id`): email or wallet. The server checks Privy's signed token against the app's public keys and needs no Privy secret.
  - Sign-In with Ethereum: single-use nonces, the domain and chain id are checked.
- Sessions are HMAC-signed, HTTP-only cookies that last a day.
- One capsule folder per account; one account can't list, read, run or delete another's capsules.
- Docker only, and models from the operator's list only. Scripted-model ids that name a file (`fake:path`) are refused, since they would read files on the server. A model with no known price is refused at startup, because spending limits couldn't work; set `CAPSORYN_PRICES` for it.
- A queue: a few agents run at a time (`--concurrent`, 1 by default) and the rest wait.
- Daily limits for the whole server (`--daily-cap`), per account (`--allowance`, `--runs-per-day`) and per run (`--run-cap`, 15 minutes). Runs going at the same time share what is left. A model call in progress can pass a limit by the cost of that one call.
- Each run is recorded before it starts, so a server that dies mid-run still charges for what was used.
- 100 MB and 5,000 files per capsule, history included, and 10 capsules per account.
- Credits are off-chain and can't be transferred. Charges round up.

Anyone can make free email addresses and wallets, so sign-in tells you who someone is; it doesn't stop one person using several accounts. The whole-server cap is what bounds the bill.

Run it on a machine, or in a virtual machine, that holds nothing else you care about.

## Not defended

- **Kernel escapes** with the default Docker runtime, which shares the host kernel. For people you don't know, use gVisor or a VM-based sandbox such as E2B.
- **Prompt injection.** Files and tool output can steer the model. The sandbox limits what that can do, not whether it happens.
- **Denial of service** on a hosted server beyond the per-command limits and spend caps.
- **A dishonest runtime.** The log and receipts show that a record wasn't changed after the fact. They can't show that the runtime that wrote it was honest.

## Reporting

Please report vulnerabilities privately through GitHub Security Advisories on the [capsoryn repository](https://github.com/capsoryn/capsoryn/security/advisories/new), not in public issues.
