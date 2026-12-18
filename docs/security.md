# Security model

Capsoryn runs code that a model writes. The design assumes that code is hostile.

## What the sandbox does

The default Docker sandbox runs each command with:

- no network (`--network none`), and no allowlist,
- 1 CPU, 1 GB of memory, 256 processes, a 256 MB `/tmp`,
- all Linux capabilities dropped and `no-new-privileges`,
- only `workspace/` mounted, and a per-command time limit (120 s by default; commands are killed, not asked to stop).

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

## Hosted mode

`capsoryn serve --hosted` adds:

- Sign-In with Ethereum: single-use nonces, the domain and chain id are checked, sessions are HMAC-signed cookies.
- One capsule folder per wallet; one wallet can't list, read, run or export another's capsules.
- Docker only, and models from an allowlist only. Scripted-model ids that name a file (`fake:path`) are refused, since they would read files on the server.
- A daily spend cap for the whole server and a per-run limit from each wallet's credits. Credits are off-chain and can't be transferred. Charges round up.

## Not defended

- **Kernel escapes.** Docker shares the host kernel. For untrusted users at scale, use a VM-based sandbox (E2B, or Docker with gVisor/Kata).
- **Prompt injection.** Files and tool output can steer the model. The sandbox limits what that can do, not whether it happens.
- **Denial of service** on a hosted server beyond the per-command limits and spend caps.
- **A dishonest runtime.** The log and receipts show that a record wasn't changed after the fact. They can't show that the runtime that wrote it was honest.

## Reporting

Please report vulnerabilities privately through GitHub Security Advisories on the [capsoryn repository](https://github.com/capsoryn/capsoryn/security/advisories/new), not in public issues.
