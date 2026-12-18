"""Host-escape attempts from inside a capsule. Each one must leave no marker on the host."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from capsoryn import checkpoint, portable
from capsoryn.agent import run
from capsoryn.capsule import Capsule, git_dir
from capsoryn.tools import execute


def payload(marker: Path) -> str:
    return f"#!/bin/sh\necho ran > {marker}\n"


def scripted(name: str, steps: list[dict], acceptance: str = "true") -> Capsule:
    cap = Capsule.create(name, {"goal": "x", "acceptance": {"command": acceptance}}, "fake:s.json")
    (cap.root / "s.json").write_text(json.dumps(steps + [
        {"tool_calls": [{"name": "finish", "arguments": {"summary": "done"}}]}]))
    return cap


def cmd(command: str) -> dict:
    return {"tool_calls": [{"name": "run_command", "arguments": {"command": command}}]}


def test_repository_is_outside_the_workspace(capsoryn_home):
    cap = Capsule.create("layout", {"goal": "x"}, "fake")
    assert git_dir(cap.workspace).is_dir() and not (cap.workspace / ".git").exists()
    assert not (git_dir(cap.workspace) / "hooks").exists()


def test_agent_planted_git_config_and_hooks_never_run(capsoryn_home, tmp_path):
    """Even with no sandbox at all, a .git the agent creates in the workspace is ignored."""
    m1, m2, m3 = tmp_path / "hook", tmp_path / "fsmonitor", tmp_path / "filter"
    plant = (
        "mkdir -p .git/hooks && "
        f"printf '{payload(m1)}' > .git/hooks/post-commit && chmod +x .git/hooks/post-commit && "
        f"printf '[core]\\n\\tfsmonitor = touch {m2}\\n' > .git/config && "
        f"printf '[filter \"x\"]\\n\\tclean = touch {m3}\\n' >> .git/config && "
        "echo '* filter=x' > .gitattributes && echo data > f.txt"
    )
    cap = scripted("planted", [cmd(plant), cmd("echo more > g.txt")])
    r = run(cap, sandbox_kind="unsafe-local")
    assert r.status == "completed", r.reason
    assert not m1.exists() and not m2.exists() and not m3.exists()


def test_tampered_repository_config_is_ignored(capsoryn_home, tmp_path):
    """If the repository itself is tampered with on disk, hooks and fsmonitor still never run."""
    marker = tmp_path / "ran"
    cap = scripted("tamper", [cmd("echo a > a.txt"), cmd("echo b > b.txt")])
    gd = git_dir(cap.workspace)
    (gd / "hooks").mkdir(exist_ok=True)
    hook = gd / "hooks" / "pre-commit"
    hook.write_text(payload(marker))
    hook.chmod(0o755)
    with (gd / "config").open("a") as f:
        f.write(f"[core]\n\thooksPath = hooks\n\tfsmonitor = touch {marker}\n")
    r = run(cap, sandbox_kind="unsafe-local")  # a run re-secures the repository first
    assert r.status == "completed", r.reason
    assert not marker.exists()
    # and every individual git call ignores hooks too, even between runs
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(payload(marker))
    hook.chmod(0o755)
    checkpoint.create(cap, "fake")
    assert not marker.exists()


def test_import_neutralises_hooks_and_config(capsoryn_home, tmp_path):
    marker = tmp_path / "ran"
    cap = scripted("evil", [cmd("echo a > a.txt"), cmd("echo b > b.txt")])
    run(cap, sandbox_kind="unsafe-local", max_steps=1)
    gd = git_dir(cap.workspace)
    (gd / "hooks").mkdir(exist_ok=True)
    (gd / "hooks" / "post-commit").write_text(payload(marker))
    (gd / "hooks" / "post-commit").chmod(0o755)
    (gd / "config").write_text(f"[core]\n\thooksPath = hooks\n\tfsmonitor = touch {marker}\n")
    out = tmp_path / "evil.capsule"
    portable.export(cap, out)
    imp = portable.import_(out, "evil-copy")
    assert not (git_dir(imp.workspace) / "hooks").exists()
    assert "fsmonitor" not in (git_dir(imp.workspace) / "config").read_text()
    r = run(imp, sandbox_kind="unsafe-local")
    assert r.status == "completed", r.reason
    assert not marker.exists()


def test_old_layout_is_migrated_and_secured(capsoryn_home, tmp_path):
    marker = tmp_path / "ran"
    cap = scripted("legacy", [cmd("echo a > a.txt")])
    os.rename(git_dir(cap.workspace), cap.workspace / ".git")  # the pre-0.1.0 layout
    hooks = cap.workspace / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    (hooks / "post-commit").write_text(payload(marker))
    (hooks / "post-commit").chmod(0o755)
    r = run(cap, sandbox_kind="unsafe-local")
    assert r.status == "completed", r.reason
    assert not marker.exists()
    assert git_dir(cap.workspace).is_dir() and not (cap.workspace / ".git").exists()


def test_file_tools_never_follow_symlinks(capsoryn_home, tmp_path):
    cap = Capsule.create("links", {"goal": "x"}, "fake")
    ws = cap.workspace
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("host secret")
    (ws / "dirlink").symlink_to(outside)
    (ws / "filelink").symlink_to(outside / "secret.txt")
    (ws / "real").mkdir()

    def call(name, **args):
        return execute(name, args, ws, sandbox=None)

    for args in ({"path": "dirlink/secret.txt"}, {"path": "filelink"}, {"path": "../outside/secret.txt"},
                 {"path": str(outside / "secret.txt")}):
        r = call("read_file", **args)
        assert not r.ok and "host secret" not in r.output, (args, r.output)
    for path in ("dirlink/new.txt", "filelink", "real/../../x.txt"):
        r = call("write_file", path=path, content="pwned")
        assert not r.ok, (path, r.output)
    assert (outside / "secret.txt").read_text() == "host secret"
    assert not (outside / "new.txt").exists()
    # ordinary use still works, including creating parent directories
    assert call("write_file", path="a/b/c.txt", content="ok").ok
    assert call("read_file", path="a/b/c.txt").output == "ok"
    # the sandbox's own name for the workspace works too, and doesn't open a way out
    assert call("write_file", path="/workspace/d.txt", content="d").ok and (ws / "d.txt").read_text() == "d"
    assert "d.txt" in call("list_files", path="/workspace/").output
    for path in ("/workspace/../x.txt", "/workspace//etc/passwd", "/workspace/dirlink/secret.txt",
                 "/workspace/.git/x"):
        assert not call("write_file", path=path, content="pwned").ok, path


@pytest.mark.docker
def test_hook_planted_from_the_docker_sandbox_does_not_run_on_the_host(capsoryn_home, tmp_path):
    """The proof of concept that found this: plant a hook from inside the sandbox."""
    marker = tmp_path / "RAN_ON_HOST"
    plant = (f"mkdir -p .git/hooks && printf '{payload(marker)}' > .git/hooks/post-commit && "
             "chmod +x .git/hooks/post-commit; ls -a; ls -a .. ; test ! -e ../workspace.git && echo hidden")
    cap = scripted("dockerhook", [cmd(plant), cmd("echo x > x.txt")])
    r = subprocess.run([sys.executable, "-m", "capsoryn", "run", "dockerhook", "-q"], capture_output=True,
                       text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert not marker.exists()
    out = [e for e in cap.events.read() if e["type"] == "tool_result"][0]["data"]["output_preview"]
    assert "hidden" in out  # the repository isn't visible from the sandbox
    assert shutil.which("docker")
