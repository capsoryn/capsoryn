"""Agent Capsule on disk (capsule-spec §1–5)."""

from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import shutil
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from . import SPEC_VERSION, __version__
from .canonical import now
from .events import EventLog
from .schema import errors

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}\Z")
DEFAULT_IMAGE = "python:3.12-slim"

# Fixed identity so workspace commit SHAs don't depend on the host (spec §8).
GIT_ENV = {
    "GIT_AUTHOR_NAME": "capsoryn",
    "GIT_AUTHOR_EMAIL": "runtime@capsoryn.invalid",
    "GIT_COMMITTER_NAME": "capsoryn",
    "GIT_COMMITTER_EMAIL": "runtime@capsoryn.invalid",
}


# Build/cache output that should never be checkpointed (it is regenerated on demand).
WORKSPACE_EXCLUDES = ["__pycache__/", "*.pyc", ".pytest_cache/", ".mypy_cache/", ".ruff_cache/"]


class CapsuleError(Exception):
    pass


def git_dir(workspace: Path) -> Path:
    """The workspace's git repository lives NEXT TO the workspace, not inside it.

    The sandbox mounts only the workspace. If the repository were inside it, code in the
    sandbox could plant a hook or a config entry (core.fsmonitor, a filter driver, ...)
    that the runtime's own git commands would then execute on the host.
    """
    return workspace.parent / "workspace.git"


# Repository config is rewritten to exactly this (see secure_git_dir).
SAFE_GIT_CONFIG = """[core]
\trepositoryformatversion = 0
\tfilemode = true
\tbare = false
\tlogallrefupdates = true
"""

# Applied to every git command the runtime runs, whatever the repository config says.
_GIT_HARDENING = [
    "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "commit.gpgsign=false",
    "-c", "tag.gpgsign=false", "-c", "core.sshCommand=false", "-c", "protocol.allow=never",
    "-c", "protocol.file.allow=always",
]


def secure_git_dir(gd: Path) -> None:
    """Reset a repository that came from elsewhere (an import, an old layout) to a known-safe state."""
    if gd.is_symlink() or not gd.is_dir():
        raise CapsuleError(f"{gd.name} must be a real directory")
    (gd / "config").write_text(SAFE_GIT_CONFIG)
    hooks = gd / "hooks"
    if hooks.is_symlink() or hooks.is_file():
        hooks.unlink()
    elif hooks.is_dir():
        shutil.rmtree(hooks)
    for rel in ("info/attributes", "objects/info/alternates", "objects/info/http-alternates", "commondir",
                "gitdir"):
        f = gd / rel
        if f.is_symlink() or f.is_file():
            f.unlink()


def _migrate_legacy(workspace: Path) -> None:
    """Capsules from before 0.1.0 kept the repository at workspace/.git: move it out."""
    gd, legacy = git_dir(workspace), workspace / ".git"
    if not gd.exists() and legacy.is_dir() and not legacy.is_symlink():
        os.rename(legacy, gd)
        secure_git_dir(gd)


def init_excludes(workspace: Path) -> None:
    p = git_dir(workspace) / "info" / "exclude"
    p.parent.mkdir(parents=True, exist_ok=True)
    existing = p.read_text().splitlines() if p.exists() else []
    missing = [x for x in WORKSPACE_EXCLUDES if x not in existing]
    if missing:
        p.write_text("\n".join([*existing, "# capsoryn", *missing]) + "\n")


# A server handling several users sets this per request instead of the env var.
HOME_OVERRIDE: ContextVar[Path | None] = ContextVar("capsoryn_home", default=None)


def home() -> Path:
    override = HOME_OVERRIDE.get()
    if override is not None:
        return override
    return Path(os.environ.get("CAPSORYN_HOME", Path.home() / ".capsoryn"))


def capsules_dir() -> Path:
    return home() / "capsules"


def git(workspace: Path, *args: str, binary: bool = False):
    """Run git on a workspace, using its repository outside the workspace and never any hooks,
    user or system config."""
    _migrate_legacy(workspace)
    env = {**os.environ, **GIT_ENV, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_TERMINAL_PROMPT": "0"}
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)
    cmd = ["git", *_GIT_HARDENING, f"--git-dir={git_dir(workspace)}", f"--work-tree={workspace}", *args]
    out = subprocess.run(cmd, env=env, capture_output=True, text=not binary, cwd=workspace)
    if binary:
        return out
    if out.returncode != 0:
        raise CapsuleError(f"git {' '.join(args)} failed: {out.stderr.strip()}")
    return out.stdout.strip()


class Capsule:
    def __init__(self, root: Path):
        self.root = root
        self.events = EventLog(root / "events.jsonl")

    # ---- paths -------------------------------------------------------------
    @property
    def workspace(self) -> Path:
        return self.root / "workspace"

    @property
    def transcript_path(self) -> Path:
        return self.root / "state" / "transcript.jsonl"

    # ---- create / open -----------------------------------------------------
    @classmethod
    def create(
        cls,
        name: str,
        task: dict[str, Any],
        model: str,
        image: str = DEFAULT_IMAGE,
        seed: Path | None = None,
        parent_dir: Path | None = None,
    ) -> Capsule:
        if not NAME_RE.match(name):
            raise CapsuleError(f"invalid name {name!r}: use a-z, 0-9, '.', '-', '_' (max 64)")
        task_errs = errors("task", task)
        if task_errs:
            raise CapsuleError("invalid task: " + "; ".join(task_errs))
        root = (parent_dir or capsules_dir()) / name
        if root.exists():
            raise CapsuleError(f"capsule {name!r} already exists at {root}")
        (root / "state").mkdir(parents=True)
        (root / "checkpoints").mkdir()
        ws = root / "workspace"
        if seed:
            shutil.copytree(seed, ws, ignore=shutil.ignore_patterns(".git"))
        else:
            ws.mkdir()
        git(ws, "init", "-q", "-b", "main")
        secure_git_dir(git_dir(ws))
        init_excludes(ws)
        git(ws, "add", "-A")
        git(ws, "commit", "-q", "--allow-empty", "-m", "capsule: initial workspace")

        ts = now()
        manifest = {
            "spec_version": SPEC_VERSION,
            "capsule_id": secrets.token_hex(16),
            "name": name,
            "created_at": ts,
            "updated_at": ts,
            "status": "created",
            "model": model,
            "head": None,
            "parent": None,
            "sandbox": {"image": image, "network": "none"},
            "credentials_required": credentials_for(model),
            "runtime": {"name": "capsoryn", "version": __version__},
        }
        cap = cls(root)
        cap._write_json("manifest.json", manifest)
        cap._write_json("task.json", task)
        cap.transcript_path.touch()
        cap.events.append("capsule_created", {"name": name, "model": model})
        return cap

    @classmethod
    def open(cls, name_or_path: str) -> Capsule:
        p = Path(name_or_path)
        root = p if (p / "manifest.json").exists() else capsules_dir() / name_or_path
        if not (root / "manifest.json").exists():
            raise CapsuleError(f"no capsule named {name_or_path!r} (looked in {root})")
        return cls(root)

    @staticmethod
    def list_all() -> list[Capsule]:
        d = capsules_dir()
        if not d.exists():
            return []
        return [Capsule(p) for p in sorted(d.iterdir()) if (p / "manifest.json").exists()]

    # ---- json files --------------------------------------------------------
    def _read_json(self, rel: str) -> dict:
        return json.loads((self.root / rel).read_text(encoding="utf-8"))

    def _write_json(self, rel: str, obj: dict) -> None:
        path = self.root / rel
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, path)  # atomic on POSIX

    @property
    def manifest(self) -> dict:
        return self._read_json("manifest.json")

    @property
    def task(self) -> dict:
        return self._read_json("task.json")

    def update_manifest(self, **fields: Any) -> dict:
        m = self.manifest
        m.update(fields)
        m["updated_at"] = now()
        self._write_json("manifest.json", m)
        return m

    # ---- transcript --------------------------------------------------------
    def transcript(self) -> list[dict]:
        if not self.transcript_path.exists():
            return []
        with open(self.transcript_path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def add_message(self, msg: dict) -> None:
        msg = {**msg, "ts": msg.get("ts") or now()}
        errs = errors("message", msg)
        if errs:
            raise CapsuleError("invalid message: " + "; ".join(errs))
        with open(self.transcript_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(msg, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())

    # ---- locking -----------------------------------------------------------
    @contextmanager
    def lock(self) -> Iterator[None]:
        """Only one runtime process may drive a capsule at a time."""
        fd = os.open(self.root / ".lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            # status probes hold a shared lock for an instant; wait them out, not a real run
            deadline = time.monotonic() + 2.0
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        raise CapsuleError("capsule is in use by another process") from None
                    time.sleep(0.05)
            yield
        finally:
            os.close(fd)

    def is_locked(self) -> bool:
        """True while a runtime process holds the capsule. Never blocks or disturbs that process."""
        try:
            fd = os.open(self.root / ".lock", os.O_CREAT | os.O_RDWR, 0o600)
        except OSError:
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True
        finally:
            os.close(fd)

    # ---- validation --------------------------------------------------------
    def validate(self) -> list[str]:
        problems: list[str] = []
        for rel, kind in (("manifest.json", "manifest"), ("task.json", "task")):
            try:
                problems += [f"{rel}: {e}" for e in errors(kind, self._read_json(rel))]
            except (OSError, json.JSONDecodeError) as e:
                problems.append(f"{rel}: {e}")
        for i, msg in enumerate(self.transcript()):
            problems += [f"transcript line {i + 1}: {e}" for e in errors("message", msg)]
        for ev in self.events.read():
            problems += [f"event {ev.get('seq')}: {e}" for e in errors("event", ev)]
        v = self.events.verify()
        if not v.ok:
            problems.append(f"events.jsonl: chain broken at seq {v.bad_seq}: {v.reason}")
        if not git_dir(self.workspace).is_dir() and not (self.workspace / ".git").is_dir():
            problems.append("workspace.git/ (the workspace repository) is missing")
        return problems


PROVIDER_PREFIXES = {
    "anthropic": "anthropic", "claude": "anthropic",
    "openai": "openai", "gpt": "openai", "o1": "openai", "o3": "openai", "o4": "openai",
    "gemini": "gemini", "deepseek": "deepseek", "ollama": "ollama", "gigachat": "gigachat",
}


PROVIDER_ENV = {
    "anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY", "deepseek": "DEEPSEEK_API_KEY",
    "gigachat": "GIGACHAT_CREDENTIALS",
}
# Other variables that satisfy a provider instead of the one above.
PROVIDER_ENV_ALT = {"gigachat": ("GIGACHAT_API_KEY", "GIGACHAT_ACCESS_TOKEN")}


def missing_keys(model: str) -> list[str]:
    """Environment variables a model needs that aren't set here (names only, never values)."""
    return [PROVIDER_ENV[p] for p in credentials_for(model)
            if p in PROVIDER_ENV and not any(
                os.environ.get(v) for v in (PROVIDER_ENV[p], *PROVIDER_ENV_ALT.get(p, ())))]


def credentials_for(model: str) -> list[str]:
    """Provider names (never keys) a model id needs."""
    if model.startswith("fake"):
        return []
    head = model.split("/", 1)[0].split("-", 1)[0].lower()
    prov = PROVIDER_PREFIXES.get(head)
    return [] if prov in (None, "ollama") else [prov]
