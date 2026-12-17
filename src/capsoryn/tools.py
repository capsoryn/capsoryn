"""The tools the agent can call. File tools never leave the workspace."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .sandbox import Sandbox

MAX_READ = 50_000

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


def safe_path(workspace: Path, rel: str) -> Path:
    """Resolve `rel` inside the workspace; refuse anything (incl. symlinks) that escapes."""
    root = workspace.resolve()
    p = (root / rel).resolve()
    if p != root and root not in p.parents:
        raise ToolError(f"path {rel!r} is outside the workspace")
    if p == root / ".git" or (root / ".git") in p.parents:
        raise ToolError("the workspace .git directory is managed by the runtime")
    return p


def execute(name: str, args: dict[str, Any], workspace: Path, sandbox: Sandbox) -> ToolResult:
    try:
        if name == "run_command":
            cmd = args.get("command")
            if not isinstance(cmd, str) or not cmd.strip():
                raise ToolError("command must be a non-empty string")
            r = sandbox.exec(cmd, float(args.get("timeout_s") or 120))
            return ToolResult(r.exit_code == 0, f"exit code: {r.exit_code}\n{r.output}")
        if name == "read_file":
            p = safe_path(workspace, str(args.get("path", "")))
            if not p.is_file():
                raise ToolError(f"no such file: {args.get('path')}")
            data = p.read_bytes()[:MAX_READ].decode("utf-8", errors="replace")
            return ToolResult(True, data)
        if name == "write_file":
            p = safe_path(workspace, str(args.get("path", "")))
            content = args.get("content")
            if not isinstance(content, str):
                raise ToolError("content must be a string")
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
            return ToolResult(True, f"wrote {len(content.encode())} bytes to {args['path']}")
        if name == "list_files":
            base = safe_path(workspace, str(args.get("path") or "."))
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
