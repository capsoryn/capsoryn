"""Sandboxes run the agent's shell commands. File tools work on the host-side workspace.

- DockerSandbox (default): one container per run, no network, capped CPU/memory/pids,
  all capabilities dropped, only the workspace mounted.
- UnsafeLocalSandbox: plain subprocess on the host. Tests and debugging only.
"""

from __future__ import annotations

import os
import secrets
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

MAX_OUTPUT = 20_000
LABEL = "sh.capsoryn.capsule"


class SandboxError(Exception):
    pass


@dataclass
class ExecResult:
    exit_code: int
    output: str
    timed_out: bool = False


def _clip(s: str) -> str:
    if len(s) <= MAX_OUTPUT:
        return s
    half = MAX_OUTPUT // 2
    return s[:half] + f"\n... [{len(s) - MAX_OUTPUT} chars truncated] ...\n" + s[-half:]


class Sandbox(Protocol):
    def start(self) -> None: ...
    def exec(self, command: str, timeout_s: float = 120) -> ExecResult: ...
    def stop(self) -> None: ...


class DockerSandbox:
    def __init__(
        self,
        workspace: Path,
        image: str,
        network: str | list[str] = "none",
        memory: str = "1g",
        cpus: str = "1",
        pids: int = 256,
        label: str = "",
        capsule_id: str = "",
    ):
        if network != "none":
            raise SandboxError("network allowlists are not implemented yet; use network 'none'")
        self.workspace = workspace.resolve()
        self.image = image
        self.memory, self.cpus, self.pids = memory, cpus, pids
        self.name = f"capsoryn-{label or 'run'}-{secrets.token_hex(4)}"
        self.capsule_id = capsule_id
        self.started = False

    @staticmethod
    def available() -> tuple[bool, str]:
        if not shutil.which("docker"):
            return False, "docker CLI not found"
        r = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True
        )
        if r.returncode != 0:
            return False, (r.stderr.strip() or "docker daemon not reachable")
        return True, f"docker {r.stdout.strip()}"

    def start(self) -> None:
        cmd = [
            "docker", "run", "-d", "--rm", "--name", self.name,
            "--label", f"{LABEL}={self.capsule_id}",
            "--network", "none",
            "--memory", self.memory, "--cpus", self.cpus, "--pids-limit", str(self.pids),
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--user", f"{os.getuid()}:{os.getgid()}",
            "--tmpfs", "/tmp:rw,size=256m",
            "-e", "HOME=/tmp",
            "-v", f"{self.workspace}:/workspace",
            "-w", "/workspace",
            self.image, "sleep", "infinity",
        ]  # fmt: skip
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise SandboxError(f"could not start sandbox: {r.stderr.strip()}")
        self.started = True

    def exec(self, command: str, timeout_s: float = 120) -> ExecResult:
        if not self.started:
            raise SandboxError("sandbox not started")
        t = max(1, int(timeout_s))
        # `timeout` inside the container kills the command itself; the outer timeout
        # is a backstop in case docker exec hangs.
        cmd = ["docker", "exec", self.name, "timeout", "-s", "KILL", str(t), "sh", "-c", command]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=t + 15)
        except subprocess.TimeoutExpired:
            return ExecResult(124, f"[timed out after {t}s]", timed_out=True)
        out = _clip((r.stdout or "") + (r.stderr or ""))
        if r.returncode == 137:
            return ExecResult(124, out + f"\n[killed: timeout {t}s or out of memory]", True)
        return ExecResult(r.returncode, out)

    def stop(self) -> None:
        if self.started:
            subprocess.run(["docker", "rm", "-f", self.name], capture_output=True)
            self.started = False


class UnsafeLocalSandbox:
    """NOT isolated. Runs commands directly on the host, in the workspace directory."""

    def __init__(self, workspace: Path):
        self.workspace = workspace.resolve()

    def start(self) -> None:
        pass

    def exec(self, command: str, timeout_s: float = 120) -> ExecResult:
        try:
            r = subprocess.run(
                ["sh", "-c", command], cwd=self.workspace, capture_output=True, text=True,
                timeout=timeout_s,
            )
        except subprocess.TimeoutExpired:
            return ExecResult(124, f"[timed out after {timeout_s}s]", timed_out=True)
        return ExecResult(r.returncode, _clip((r.stdout or "") + (r.stderr or "")))

    def stop(self) -> None:
        pass


def cleanup_orphans(capsule_id: str) -> int:
    """Remove containers left behind by a run of this capsule that died (e.g. kill -9)."""
    if not shutil.which("docker"):
        return 0
    r = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label={LABEL}={capsule_id}"],
        capture_output=True, text=True,
    )
    ids = r.stdout.split()
    if ids:
        subprocess.run(["docker", "rm", "-f", *ids], capture_output=True)
    return len(ids)


def make_sandbox(kind: str, workspace: Path, manifest: dict) -> Sandbox:
    if kind == "docker":
        sb = manifest["sandbox"]
        return DockerSandbox(workspace, sb["image"], sb["network"], label=manifest["name"][:20],
                             capsule_id=manifest["capsule_id"])
    if kind == "unsafe-local":
        return UnsafeLocalSandbox(workspace)
    raise SandboxError(f"unknown sandbox {kind!r} (use 'docker' or 'unsafe-local')")
