"""Checkpoints, restore and crash recovery (capsule-spec §7).

Write order for a checkpoint, chosen so a crash at any point leaves a recoverable capsule:
  1. commit the workspace          (an extra commit is harmless)
  2. write checkpoints/<id>.json   (an orphan file is deleted on recovery)
  3. append the `checkpoint` event (from here on, the checkpoint exists)
  4. set manifest.head             (re-derived from the log on recovery)
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from .canonical import canonical_json, now, sha256_hex
from .capsule import Capsule, CapsuleError, git, git_dir
from .events import merkle_root


def state_sha256(cap: Capsule) -> str:
    state = cap.root / "state"
    files = {
        p.relative_to(state).as_posix(): sha256_hex(p.read_bytes())
        for p in sorted(state.rglob("*"))
        if p.is_file()
    }
    return sha256_hex(canonical_json(files))


def _cp_path(cap: Capsule, cp_id: str) -> Path:
    return cap.root / "checkpoints" / f"{cp_id}.json"


def load(cap: Capsule, cp_id: str) -> dict:
    p = _cp_path(cap, cp_id)
    if not p.exists():
        raise CapsuleError(f"no checkpoint {cp_id!r}")
    return json.loads(p.read_text(encoding="utf-8"))


def committed_ids(cap: Capsule) -> list[str]:
    """Checkpoint ids that have a `checkpoint` event in the log, oldest first."""
    return [e["data"]["id"] for e in cap.events.read() if e["type"] == "checkpoint"]


def list_all(cap: Capsule) -> list[dict]:
    return [load(cap, i) for i in committed_ids(cap)]


def _next_id(cap: Capsule) -> str:
    nums = [int(p.stem.split("-")[1]) for p in (cap.root / "checkpoints").glob("cp-*.json")]
    return f"cp-{(max(nums) + 1 if nums else 1):04d}"


def create(cap: Capsule, model: str, usage: dict | None = None) -> dict:
    ids = committed_ids(cap)
    prev = load(cap, ids[-1]) if ids else None
    events = cap.events.read()
    first = prev["events"]["to"] + 1 if prev else 0
    last = events[-1]["seq"]
    cp_id = _next_id(cap)
    git(cap.workspace, "add", "-A")
    git(cap.workspace, "commit", "-q", "--allow-empty", "-m", cp_id)
    commit = git(cap.workspace, "rev-parse", "HEAD")
    record = {
        "id": cp_id,
        "parent": cap.manifest["head"],
        "created_at": now(),
        "model": model,
        "workspace_commit": commit,
        "state_sha256": state_sha256(cap),
        "transcript_len": len(cap.transcript()),
        "events": {"from": first, "to": last},
        "event_root": merkle_root([e["hash"] for e in events if first <= e["seq"] <= last]),
        "usage": usage or {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0},
    }
    _snapshot_state(cap, cp_id)
    cap._write_json(f"checkpoints/{cp_id}.json", record)
    cap.events.append("checkpoint", {
        "id": cp_id, "workspace_commit": commit, "state_sha256": record["state_sha256"],
        "event_root": record["event_root"],
    })  # fmt: skip
    cap.update_manifest(head=cp_id)
    return record


def _snap_dir(cap: Capsule, cp_id: str) -> Path:
    return cap.root / "checkpoints" / f"{cp_id}.state"


def _snapshot_state(cap: Capsule, cp_id: str) -> None:
    """Copy state files other than the (append-only) transcript, e.g. summary.md."""
    state, snap = cap.root / "state", _snap_dir(cap, cp_id)
    if snap.exists():
        shutil.rmtree(snap)
    for p in state.rglob("*"):
        if p.is_file() and p.name != "transcript.jsonl":
            dst = snap / p.relative_to(state)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)


def _restore_state(cap: Capsule, cp_id: str) -> None:
    state, snap = cap.root / "state", _snap_dir(cap, cp_id)
    for p in list(state.rglob("*")):
        if p.is_file() and p.name != "transcript.jsonl":
            p.unlink()
    if snap.exists():
        for p in snap.rglob("*"):
            if p.is_file():
                dst = state / p.relative_to(snap)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, dst)


def _reset_to(cap: Capsule, record: dict) -> int:
    """Make workspace and state match `record`. Returns transcript lines dropped."""
    for d, subs, _ in os.walk(cap.workspace):  # the sandbox may have made folders we can't empty
        for s in subs:
            if not os.path.islink(os.path.join(d, s)):
                os.chmod(os.path.join(d, s), 0o755)
    git(cap.workspace, "reset", "-q", "--hard", record["workspace_commit"])
    git(cap.workspace, "clean", "-q", "-fdx")
    _restore_state(cap, record["id"])
    lines = cap.transcript_path.read_text(encoding="utf-8").splitlines(keepends=True)
    keep = record["transcript_len"]
    if len(lines) != keep:
        cap.transcript_path.write_text("".join(lines[:keep]), encoding="utf-8")
    return max(0, len(lines) - keep)


def discard_step(cap: Capsule) -> None:
    """Put files and conversation back to the current checkpoint now, whatever the step left."""
    _reset_to(cap, load(cap, cap.manifest["head"]))


def restore(cap: Capsule, cp_id: str) -> dict:
    """Move the capsule back to a checkpoint. Later checkpoints stay as history."""
    if cp_id not in committed_ids(cap):
        raise CapsuleError(f"no committed checkpoint {cp_id!r}")
    record = load(cap, cp_id)
    dropped = _reset_to(cap, record)
    if state_sha256(cap) != record["state_sha256"]:
        raise CapsuleError(f"state after restore does not match {cp_id} (capsule damaged?)")
    cap.events.append("restore", {"to_checkpoint": cp_id, "dropped_messages": dropped})
    status = cap.manifest["status"]
    cap.update_manifest(head=cp_id, status="paused" if status != "created" else status)
    return record


def clear_git_locks(workspace: Path) -> int:
    gd = git_dir(workspace) if git_dir(workspace).is_dir() else workspace / ".git"
    locks = [p for p in gd.rglob("*.lock") if p.is_file() and "objects" not in p.parts]
    for p in locks:
        p.unlink()
    return len(locks)


@dataclass
class Recovery:
    needed: bool
    head: str | None = None
    dropped_messages: int = 0
    workspace_dirty: bool = False
    orphans_removed: int = 0


def recover_if_needed(cap: Capsule) -> Recovery:
    """Bring a capsule whose last run died mid-step back to its head checkpoint.

    Call with the capsule lock held. Safe to call on a healthy capsule (no-op).
    """
    # A run killed while git was writing leaves lock files that block every later git
    # command. We hold the capsule lock, so no other capsoryn process is using this repo.
    stale_locks = clear_git_locks(cap.workspace)
    ids = committed_ids(cap)
    orphans = 0
    for p in (cap.root / "checkpoints").glob("cp-*.json"):
        if p.stem not in ids:
            p.unlink()
            orphans += 1
    for p in (cap.root / "checkpoints").glob("cp-*.state"):
        if p.name.removesuffix(".state") not in ids:
            shutil.rmtree(p)
    if not ids:
        return Recovery(False, orphans_removed=orphans)

    # The log is the source of truth for head: last checkpoint or restore target.
    head = ids[-1]
    for e in cap.events.read():
        if e["type"] == "checkpoint":
            head = e["data"]["id"]
        elif e["type"] == "restore":
            head = e["data"]["to_checkpoint"]
    record = load(cap, head)

    dirty = bool(git(cap.workspace, "status", "--porcelain"))
    moved = git(cap.workspace, "rev-parse", "HEAD") != record["workspace_commit"]
    t_len = len(cap.transcript())
    m = cap.manifest
    state_moved = state_sha256(cap) != record["state_sha256"]
    if not (stale_locks or dirty or moved or state_moved
            or t_len != record["transcript_len"] or m["head"] != head):
        return Recovery(False, head, orphans_removed=orphans)

    dropped = _reset_to(cap, record)
    cap.events.append("recover", {
        "to_checkpoint": head, "dropped_messages": dropped,
        "workspace_dirty": dirty or moved, "previous_status": m["status"],
    })  # fmt: skip
    cap.update_manifest(head=head)
    return Recovery(True, head, dropped, dirty or moved, orphans)
