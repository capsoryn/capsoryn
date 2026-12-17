# Security

Please report vulnerabilities privately through GitHub Security Advisories on this repository, not in public issues.

Areas that matter most: sandbox escape (including through files the agent writes into the workspace), credentials ending up in capsules or logs, and tampering with the event log in a way that `verify` doesn't catch.

The full model, including what is not defended, is in [docs/security.md](docs/security.md).
