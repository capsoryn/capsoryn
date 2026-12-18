"""The tools the agent can call. File tools never leave the workspace."""

from __future__ import annotations

import math
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .sandbox import Sandbox

MAX_READ = 50_000
DEFAULT_COMMAND_S = 120.0

TOOLS: list[dict[str, Any]] = [
    {
        "name": "run_command",
        "description": "Run a shell command in the workspace (sandboxed, no network). "
        "Returns exit code and combined stdout/stderr.",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "timeout_s": {"type": "number", "description": "default 120"},
            },
            "required": ["command"],
        },
    },
    {
        "name": "read_file",
        "description": "Read a UTF-8 text file from the workspace.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Create or overwrite a text file in the workspace (parent dirs are created).",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
    },
    {
        "name": "list_files",
        "description": "List files under a workspace directory (recursive, skips .git).",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
    },
    {
        "name": "finish",
        "description": "Call when the task is complete. Give a short summary of what you did.",
        "parameters": {
            "type": "object",
            "properties": {"summary": {"type": "string"}},
            "required": ["summary"],
        },
    },
]


@dataclass
class ToolResult:
    ok: bool
    output: str
    finished: bool = False


class ToolError(Exception):
    pass


def workspace_path(value: Any) -> str:
    """The path a file tool was given, relative to the workspace. The sandbox mounts it at
    /workspace, so a model may well use that absolute path; every check still runs after this."""
    rel = str(value or "")
    if rel == "/workspace":
        return "."
    return rel.removeprefix("/workspace/")


def safe_path(workspace: Path, rel: str) -> Path:
    """Resolve `rel` inside the workspace; refuse anything (incl. symlinks) that escapes."""
    root = workspace.resolve()
    p = (root / rel).resolve()
    if p != root and root not in p.parents:
        raise ToolError(f"path {rel!r} is outside the workspace")
    if p == root / ".git" or (root / ".git") in p.parents:
        raise ToolError("the workspace .git directory is managed by the runtime")
    return p


def _open_beneath(workspace: Path, rel: str, flags: int, make_parents: bool = False) -> int:
    """Open `rel` inside the workspace without following any symlink on the way.

    Each component is opened relative to the previous one with O_NOFOLLOW, so a symlink
    that code in the sandbox swaps in at any moment can't send a host-side read or write
    outside the workspace.
    """
    parts = [p for p in rel.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or rel.startswith("/") or ".." in parts:
        raise ToolError(f"path {rel!r} must be relative and stay inside the workspace")
    if parts[0] == ".git":
        raise ToolError("the workspace .git directory is managed by the runtime")
    nofollow_dir = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    dfd = os.open(workspace.resolve(), os.O_RDONLY | os.O_DIRECTORY)
    try:
        for comp in parts[:-1]:
            try:
                nfd = os.open(comp, nofollow_dir, dir_fd=dfd)
            except FileNotFoundError:
                if not make_parents:
                    raise ToolError(f"no such file: {rel}") from None
                os.mkdir(comp, 0o755, dir_fd=dfd)
                nfd = os.open(comp, nofollow_dir, dir_fd=dfd)
            except (NotADirectoryError, OSError) as e:
                raise ToolError(f"path {rel!r} goes through a symlink or a file") from e
            os.close(dfd)
            dfd = nfd
        try:
            # O_NONBLOCK: opening a named pipe would otherwise wait for its other end forever
            return os.open(parts[-1], flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644, dir_fd=dfd)
        except FileNotFoundError:
            raise ToolError(f"no such file: {rel}") from None
        except OSError as e:
            raise ToolError(f"cannot open {rel!r}: it is a symlink or not a regular file") from e
    finally:
        os.close(dfd)


def command_timeout(value: Any) -> float:
    """The model picks a command's time limit; a server can set the most it may ask for."""
    try:
        t = float(value or DEFAULT_COMMAND_S)
    except (TypeError, ValueError):
        t = DEFAULT_COMMAND_S
    if not math.isfinite(t) or t <= 0:
        t = DEFAULT_COMMAND_S
    return min(t, float(os.environ.get("CAPSORYN_MAX_COMMAND_S") or 3600))


def execute(name: str, args: dict[str, Any], workspace: Path, sandbox: Sandbox) -> ToolResult:
    try:
        if name == "run_command":
            cmd = args.get("command")
            if not isinstance(cmd, str) or not cmd.strip():
                raise ToolError("command must be a non-empty string")
            r = sandbox.exec(cmd, command_timeout(args.get("timeout_s")))
            return ToolResult(r.exit_code == 0, f"exit code: {r.exit_code}\n{r.output}")
        if name == "read_file":
            rel = workspace_path(args.get("path"))
            safe_path(workspace, rel)
            fd = _open_beneath(workspace, rel, os.O_RDONLY)
            with os.fdopen(fd, "rb") as f:
                if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    raise ToolError(f"not a regular file: {rel}")
                data = f.read(MAX_READ).decode("utf-8", errors="replace")
            return ToolResult(True, data)
        if name == "write_file":
            rel = workspace_path(args.get("path"))
            safe_path(workspace, rel)
            content = args.get("content")
            if not isinstance(content, str):
                raise ToolError("content must be a string")
            fd = _open_beneath(workspace, rel, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, make_parents=True)
            with os.fdopen(fd, "wb") as f:
                if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    raise ToolError(f"not a regular file: {rel}")
                f.write(content.encode("utf-8"))
            return ToolResult(True, f"wrote {len(content.encode())} bytes to {args['path']}")
        if name == "list_files":
            base = safe_path(workspace, workspace_path(args.get("path")) or ".")
            root = workspace.resolve()
            files = []
            for dirpath, dirnames, filenames in os.walk(base):
                dirnames[:] = sorted(d for d in dirnames if d != ".git")
                for f in sorted(filenames):
                    files.append(str((Path(dirpath) / f).relative_to(root)))
                if len(files) > 2000:
                    files.append("... (truncated)")
                    break
            return ToolResult(True, "\n".join(files) or "(empty)")
        if name == "finish":
            return ToolResult(True, str(args.get("summary", "")), finished=True)
        raise ToolError(f"unknown tool {name!r}")
    except ToolError as e:
        return ToolResult(False, f"error: {e}")
