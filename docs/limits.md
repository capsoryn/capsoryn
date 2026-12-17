# Honest limits

Capsoryn is useful because of what it keeps. These are the things it does not do.

**Switching models moves the work, not the mind.** A capsule carries the task, the conversation, the files, the agent's notes and every tool result. It does not carry a model's hidden state, because there is no such thing to carry between providers. Model B reads what model A did and continues; it may choose differently than A would have. The [bench](bench.md) measures how often a task still gets done after a handover.

**A receipt proves the record, not the result.** An on-chain receipt shows that a capsule's log hasn't changed since the receipt was published. It does not show that the agent's code is correct, that its tests are meaningful, or that the log was honest when it was written. Anyone can publish a receipt for anything, so check who submitted it (`capsoryn verify --onchain` does).

**Migration moves state, not running processes.** You move a capsule between checkpoints. A command that was running when you exported doesn't continue on the new machine; the step runs again after import.

**A crash costs one step.** After a crash or a lost sandbox, the step in progress is rolled back and runs again. A model call that was in flight is paid for twice. Side effects outside the workspace (for example a network call, if you allow network) are not rolled back.

**Compaction loses detail.** When a conversation outgrows a smaller model's window, older turns are replaced by a summary. The full transcript stays in the capsule, but the model sees only the summary.

**The sandbox has no network at all.** There is no allowlist yet. Tasks that need to install packages must have them in the image.

**Hosted mode is for a small, invite-only demo.** It runs on one machine and keeps credits in a local SQLite ledger. It isn't built for many users or for untrusted code at scale.

**Pre-1.0.** The capsule spec is version 0.1. It may change before 1.0, and imports refuse capsules from a newer major version.
