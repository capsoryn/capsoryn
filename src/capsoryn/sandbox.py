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
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

MAX_OUTPUT = 20_000
LABEL = "sh.capsoryn.capsule"


class SandboxError(Exception):
    pass


class SandboxLost(SandboxError):
    """The sandbox itself went away mid-run (container killed, daemon restarted).

    Not a tool result: the step in progress is unreliable, so the run stops and the next
    run rolls back to the last checkpoint and redoes it.
    """


class WorkspaceFull(SandboxError):
    """The capsule grew past its storage limit, so its sandbox was stopped."""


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


def run_capped(cmd: list[str], timeout_s: float) -> tuple[int, str]:
    """Run `cmd`, keeping only the first and last part of its output.

    The output comes from code we don't trust, so it is never held in full: a command that
    prints gigabytes costs this process a few kilobytes. Raises subprocess.TimeoutExpired.
    """
    half = MAX_OUTPUT // 2
    head, tail, total = bytearray(), bytearray(), 0
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def read() -> None:
        nonlocal total
        assert p.stdout is not None
        while chunk := p.stdout.read1(65536):
            total += len(chunk)
            room = half - len(head)
            if room > 0:
                head.extend(chunk[:room])
                chunk = chunk[room:]
            tail.extend(chunk)
            del tail[:-half]

    t = threading.Thread(target=read, daemon=True)
    t.start()
    try:
        p.wait(timeout_s)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        raise
    finally:
        t.join(5)
    if total <= len(head) + len(tail):
        return p.returncode, bytes(head + tail).decode("utf-8", "replace")
    cut = total - len(head) - len(tail)
    return p.returncode, (head.decode("utf-8", "replace") + f"\n... [{cut} bytes truncated] ...\n"
                          + tail.decode("utf-8", "replace"))


def tree_exceeds(root: Path, max_bytes: int, max_files: int) -> bool:
    """True once `root` holds more than either limit. Stops counting there; never follows symlinks."""
    size = files = 0
    stack = [str(root)]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    files += 1
                    try:
                        size += e.stat(follow_symlinks=False).st_size
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                    except OSError:
                        continue
                    if size > max_bytes or files > max_files:
                        return True
        except OSError:
            continue
    return False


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
        self.memory = os.environ.get("CAPSORYN_SANDBOX_MEMORY") or memory
        self.cpus, self.pids = cpus, pids
        # e.g. "runsc" (gVisor), for code from people you don't know
        self.runtime = os.environ.get("CAPSORYN_DOCKER_RUNTIME") or ""
        self.max_mb = int(os.environ.get("CAPSORYN_CAPSULE_MAX_MB") or 0)
        self.max_files = int(os.environ.get("CAPSORYN_CAPSULE_MAX_FILES") or 20_000)
        self.full = False
        self._stopped = threading.Event()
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
            *(["--runtime", self.runtime] if self.runtime else []),
            "--read-only",  # only /workspace and /tmp are writable
            "--memory", self.memory, "--memory-swap", self.memory, "--cpus", self.cpus,
            "--pids-limit", str(self.pids),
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
        if self.max_mb:
            threading.Thread(target=self._watch_size, daemon=True).start()

    def _watch_size(self) -> None:
        """Stop the container when the capsule (files and their history) outgrows its limit."""
        while not self._stopped.wait(1.0):
            if tree_exceeds(self.workspace.parent, self.max_mb * 1_000_000, self.max_files):
                self.full = True
                subprocess.run(["docker", "kill", self.name], capture_output=True)
                return

    def check_size(self) -> None:
        if self.full:
            raise WorkspaceFull(f"the agent's files passed the limit of {self.max_mb} MB or "
                                f"{self.max_files} files")

    def exec(self, command: str, timeout_s: float = 120) -> ExecResult:
        if not self.started:
            raise SandboxError("sandbox not started")
        t = max(1, int(timeout_s))
        # `timeout` inside the container kills the command itself; the outer timeout
        # is a backstop in case docker exec hangs.
        cmd = ["docker", "exec", self.name, "timeout", "-s", "KILL", str(t), "sh", "-c", command]
        try:
            code, out = run_capped(cmd, t + 15)
        except subprocess.TimeoutExpired:
            self.check_size()
            return ExecResult(124, f"[timed out after {t}s]", timed_out=True)
        self.check_size()
        if code != 0 and not self.alive():
            time.sleep(0.1)
            self.check_size()
            raise SandboxLost(f"sandbox container {self.name} stopped unexpectedly (exit {code})")
        if code == 137:
            return ExecResult(124, out + f"\n[killed: timeout {t}s or out of memory]", True)
        return ExecResult(code, out)

    def alive(self) -> bool:
        r = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", self.name],
                           capture_output=True, text=True)
        return r.returncode == 0 and r.stdout.strip() == "true"

    def stop(self) -> None:
        self._stopped.set()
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


class E2BSandbox:
    """Runs commands in an E2B cloud sandbox (the `e2b` extra, E2B_API_KEY).

    The capsule's workspace on this machine stays the source of truth: before each
    command it is uploaded, and afterwards the remote result is downloaded back, so
    checkpoints, file tools and export work exactly as with Docker.
    """

    REMOTE = "/home/user/workspace"

    def __init__(self, workspace: Path, capsule_id: str = "", template: str | None = None,
                 client_factory=None):
        self.workspace = workspace.resolve()
        self.capsule_id = capsule_id
        self.template = template or os.environ.get("CAPSORYN_E2B_TEMPLATE") or None
        self._factory = client_factory
        self.sbx = None

    def start(self) -> None:
        factory = self._factory
        if factory is None:
            try:
                from e2b import Sandbox as _E2B
            except ImportError as e:
                raise SandboxError(
                    "E2B sandbox needs: pip install 'capsoryn[e2b] @ git+https://github.com/capsoryn/capsoryn'"
                ) from e
            if not os.environ.get("E2B_API_KEY"):
                raise SandboxError("E2B sandbox needs E2B_API_KEY in the environment")
            factory = _E2B.create
        try:
            self.sbx = factory(template=self.template, timeout=3600, allow_internet_access=False,
                               metadata={"capsoryn_capsule": self.capsule_id})
        except Exception as e:
            raise SandboxError(f"could not start E2B sandbox: {type(e).__name__}: {e}") from e
        self._run(f"mkdir -p {self.REMOTE}", 60, cwd=None)

    def _run(self, cmd: str, timeout: float, cwd: str | None = REMOTE) -> ExecResult:
        try:
            r = self.sbx.commands.run(cmd, cwd=cwd, timeout=timeout)
            return ExecResult(r.exit_code, (r.stdout or "") + (r.stderr or ""))
        except Exception as e:
            code = getattr(e, "exit_code", None)
            if code is not None:  # CommandExitException carries the result
                return ExecResult(code, (getattr(e, "stdout", "") or "") + (getattr(e, "stderr", "") or ""))
            if "Timeout" in type(e).__name__:
                return ExecResult(124, f"[timed out after {timeout}s]", timed_out=True)
            raise SandboxError(f"E2B error: {type(e).__name__}: {e}") from e

    def _push(self) -> None:
        import io
        import tarfile

        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for p in sorted(self.workspace.iterdir()):
                if p.name != ".git":
                    tar.add(p, arcname=p.name)
        self.sbx.files.write("/tmp/capsoryn-in.tgz", buf.getvalue())
        r = self._run(f"find {self.REMOTE} -mindepth 1 -delete && "
                      f"tar -xzf /tmp/capsoryn-in.tgz -C {self.REMOTE}", 300)
        if r.exit_code != 0:
            raise SandboxError(f"E2B upload failed: {r.output[:300]}")

    def _pull(self) -> None:
        import io
        import tarfile

        r = self._run(f"tar -czf /tmp/capsoryn-out.tgz -C {self.REMOTE} --exclude=./.git .", 300)
        if r.exit_code != 0:
            raise SandboxError(f"E2B download failed: {r.output[:300]}")
        data = self.sbx.files.read("/tmp/capsoryn-out.tgz", format="bytes")
        for p in self.workspace.iterdir():
            if p.name == ".git":
                continue
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p)
            else:
                p.unlink()
        with tarfile.open(fileobj=io.BytesIO(bytes(data)), mode="r:gz") as tar:
            tar.extractall(self.workspace, filter="data")

    def exec(self, command: str, timeout_s: float = 120) -> ExecResult:
        if self.sbx is None:
            raise SandboxError("sandbox not started")
        import shlex

        t = max(1, int(timeout_s))
        self._push()
        r = self._run(f"timeout -s KILL {t} sh -c {shlex.quote(command)}", t + 15)
        if r.exit_code == 137:
            r = ExecResult(124, r.output + f"\n[killed: timeout {t}s or out of memory]", True)
        self._pull()
        return ExecResult(r.exit_code, _clip(r.output), r.timed_out)

    def stop(self) -> None:
        if self.sbx is not None:
            try:
                self.sbx.kill()
            finally:
                self.sbx = None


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
    if kind == "e2b":
        return E2BSandbox(workspace, capsule_id=manifest["capsule_id"])
    if kind == "unsafe-local":
        return UnsafeLocalSandbox(workspace)
    raise SandboxError(f"unknown sandbox {kind!r} (use 'docker', 'e2b' or 'unsafe-local')")
