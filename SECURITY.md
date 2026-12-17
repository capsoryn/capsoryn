# Security

Please report vulnerabilities privately through GitHub Security Advisories on this repository, not in public issues.

Areas that matter most: sandbox escape, workspace path traversal, credentials ending up in capsules or logs, and tampering with the event log in a way that `verify` doesn't catch.

Design rules:
- API keys come from the environment or credential store. They are never passed into the sandbox and never written to a capsule.
- Errors are scrubbed of key-shaped strings before they are logged.
- The default sandbox has no network, no Linux capabilities, capped CPU/memory/pids and only the workspace mounted.
- `unsafe-local` is not a sandbox.
