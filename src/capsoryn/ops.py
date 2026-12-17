"""Model switching, forking, comparing and promoting branches."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import checkpoint
from .canonical import sha256_hex
from .capsule import (
    Capsule,
    CapsuleError,
    credentials_for,
    git,
    git_dir,
    init_excludes,
    missing_keys,
    secure_git_dir,
)


def adopt_model(cap: Capsule, model: str, search: list[Path] | None = None) -> str:
    """Return the model id to store in `cap`. A fake script given by path is copied into
    the capsule, so the capsule stays self-contained and portable."""
    if not model.startswith("fake:"):
        return model
    rel = model.split(":", 1)[1]
    inside = not Path(rel).is_absolute() and ".." not in Path(rel).parts
    if inside and (cap.root / rel).is_file():
        return model
    for base in [Path.cwd(), *(search or [])]:
        src = Path(rel) if Path(rel).is_absolute() else base / rel
        if src.is_file():
            data = src.read_bytes()
            name = f"fake-{sha256_hex(data)[:8]}.json"
            (cap.root / name).write_bytes(data)
            return f"fake:{name}"
    raise CapsuleError(f"fake model script not found: {rel}")


# --------------------------------------------------------------------------- switch


def switch(cap: Capsule, model: str) -> str:
    missing = missing_keys(model)
    if missing:
        raise CapsuleError(f"{model} needs {', '.join(missing)}. Set it and switch again; "
                           "the capsule is unchanged.")
    with cap.lock():
        m = cap.manifest
        new = adopt_model(cap, model)
        if new == m["model"]:
            raise CapsuleError(f"already using {new}")
        cap.events.append("model_switch", {"from": m["model"], "to": new})
        cap.update_manifest(model=new, credentials_required=credentials_for(new))
        return new


# --------------------------------------------------------------------------- fork


def _branch_name(parent: Capsule, i: int) -> str:
    base = parent.manifest["name"][:56]
    n = i
    while (parent.root.parent / f"{base}.b{n}").exists():
        n += 1
    return f"{base}.b{n}"


def fork(parent: Capsule, cp_id: str, models: list[str]) -> list[Capsule]:
    if not models:
        raise CapsuleError("give at least one model")
    children: list[Capsule] = []
    with parent.lock():
        if cp_id not in checkpoint.committed_ids(parent):
            raise CapsuleError(f"no committed checkpoint {cp_id!r}")
        record = checkpoint.load(parent, cp_id)
        pm = parent.manifest
        lines = parent.transcript_path.read_text(encoding="utf-8").splitlines(keepends=True)
        for i, model in enumerate(models, start=1):
            name = _branch_name(parent, i)
            child = Capsule.create(name, parent.task, model, image=pm["sandbox"]["image"],
                                   parent_dir=parent.root.parent)
            # Workspace: a copy of the parent's repository positioned at the fork point
            # (shares history with the parent, including commits a restore moved away from).
            shutil.rmtree(git_dir(child.workspace))
            shutil.copytree(git_dir(parent.workspace), git_dir(child.workspace), symlinks=True)
            secure_git_dir(git_dir(child.workspace))
            init_excludes(child.workspace)
            git(child.workspace, "reset", "-q", "--hard", record["workspace_commit"])
            git(child.workspace, "clean", "-q", "-fdx")
            # State: transcript up to the checkpoint, plus its state snapshot.
            child.transcript_path.write_text("".join(lines[: record["transcript_len"]]),
                                             encoding="utf-8")
            snap = parent.root / "checkpoints" / f"{cp_id}.state"
            if snap.exists():
                shutil.copytree(snap, child.root / "state", dirs_exist_ok=True)
            child_model = adopt_model(child, model, search=[parent.root])
            child.update_manifest(
                model=child_model,
                credentials_required=credentials_for(child_model),
                parent={"capsule_id": pm["capsule_id"], "checkpoint": cp_id},
            )
            child.events.append("fork", {
                "from_capsule": pm["capsule_id"], "from_checkpoint": cp_id,
                "from_event_root": record["event_root"], "model": child_model,
            })  # fmt: skip
            checkpoint.create(child, child_model)
            parent.events.append("fork", {
                "from_checkpoint": cp_id, "branch": name,
                "branch_capsule_id": child.manifest["capsule_id"], "model": child_model,
            })  # fmt: skip
            children.append(child)
    return children


def branches(parent: Capsule) -> list[Capsule]:
    pid = parent.manifest["capsule_id"]
    return [
        c for c in Capsule.list_all()
        if (c.manifest.get("parent") or {}).get("capsule_id") == pid
    ]  # fmt: skip


# --------------------------------------------------------------------------- compare


@dataclass
class BranchStats:
    name: str
    model: str
    status: str
    passed: bool | None
    steps: int
    tokens: int
    cost_usd: float
    wall_s: float
    files_changed: int
    insertions: int
    deletions: int


def _ts(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%fZ")


def stats(child: Capsule) -> BranchStats:
    events = child.events.read()
    calls = [e["data"] for e in events if e["type"] == "model_call"]
    acc = [e["data"]["passed"] for e in events if e["type"] == "acceptance"]
    wall, start = 0.0, None
    for e in events:
        if e["type"] == "run_started":
            start = _ts(e["ts"])
        elif e["type"] == "run_ended" and start:
            wall += (_ts(e["ts"]) - start).total_seconds()
            start = None
    base = checkpoint.load(child, checkpoint.committed_ids(child)[0])["workspace_commit"]
    files = ins = dels = 0
    for line in git(child.workspace, "diff", "--numstat", base, "HEAD").splitlines():
        a, d, _ = line.split("\t", 2)
        files += 1
        ins += int(a) if a.isdigit() else 0
        dels += int(d) if d.isdigit() else 0
    m = child.manifest
    return BranchStats(
        m["name"], m["model"], m["status"], acc[-1] if acc else None, len(calls),
        sum(c["input_tokens"] + c["output_tokens"] for c in calls),
        round(sum(c["cost_usd"] for c in calls), 6), round(wall, 2), files, ins, dels,
    )


def rank(rows: list[BranchStats]) -> list[BranchStats]:
    """Passing branches first; then cheaper, then fewer steps, then faster."""
    return sorted(rows, key=lambda r: (r.passed is not True, r.cost_usd, r.steps, r.wall_s))


# --------------------------------------------------------------------------- promote


def promote(parent: Capsule, branch_name: str) -> dict:
    child = Capsule.open(str(parent.root.parent / branch_name))
    cm = child.manifest
    if (cm.get("parent") or {}).get("capsule_id") != parent.manifest["capsule_id"]:
        raise CapsuleError(f"{branch_name} is not a branch of {parent.manifest['name']}")
    with parent.lock(), child.lock():
        # Workspace: take the branch's commits (they descend from the fork point).
        git(parent.workspace, "fetch", "-q", str(git_dir(child.workspace)), "HEAD")
        git(parent.workspace, "reset", "-q", "--hard", "FETCH_HEAD")
        git(parent.workspace, "clean", "-q", "-fdx")
        # State: the branch transcript starts with the parent's, so it replaces it.
        state = parent.root / "state"
        shutil.rmtree(state)
        shutil.copytree(child.root / "state", state)
        model = cm["model"]
        if model.startswith("fake:"):
            shutil.copyfile(child.root / model.split(":", 1)[1], parent.root / model.split(":", 1)[1])
        head = checkpoint.load(child, child.manifest["head"])
        parent.events.append("promote", {
            "branch": cm["name"], "branch_capsule_id": cm["capsule_id"],
            "branch_checkpoint": head["id"], "branch_event_root": head["event_root"],
            "model": model,
        })  # fmt: skip
        base = checkpoint.load(parent, parent.manifest["head"])["usage"]
        calls = [e["data"] for e in child.events.read() if e["type"] == "model_call"]
        usage = {
            "input_tokens": base["input_tokens"] + sum(c["input_tokens"] for c in calls),
            "output_tokens": base["output_tokens"] + sum(c["output_tokens"] for c in calls),
            "cost_usd": round(base["cost_usd"] + sum(c["cost_usd"] for c in calls), 6),
        }
        parent.update_manifest(model=model, credentials_required=credentials_for(model))
        record = checkpoint.create(parent, model, usage)
        parent.update_manifest(status=cm["status"] if cm["status"] != "running" else "paused")
        return record


def describe(rows: list[BranchStats]) -> str:
    return json.dumps([r.__dict__ for r in rows], indent=2)
