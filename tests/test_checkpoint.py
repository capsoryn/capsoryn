import json
import os
import random
import signal
import subprocess
import sys
import time

import pytest

from capsoryn import checkpoint
from capsoryn.agent import run
from capsoryn.capsule import Capsule, git
from capsoryn.events import merkle_root
from capsoryn.schema import errors

# Slow-ish script so a kill can land in the middle of a step.
SCRIPT = [
    {"tool_calls": [{"name": "write_file", "arguments": {"path": "a.txt", "content": "a"}}]},
    {"tool_calls": [{"name": "run_command", "arguments": {"command": "sleep 0.4"}}]},
    {"tool_calls": [{"name": "write_file", "arguments": {"path": "b.txt", "content": "b"}}]},
    {"tool_calls": [{"name": "run_command", "arguments": {"command": "sleep 0.4 && echo ok > c.txt"}}]},
    {"tool_calls": [{"name": "finish", "arguments": {"summary": "done"}}]},
]
TASK = {"goal": "make a, b, c",
        "acceptance": {"command": "test -f a.txt && test -f b.txt && test -f c.txt"}}


def make(name="cp"):
    cap = Capsule.create(name, TASK, "fake:fake-script.json")
    (cap.root / "fake-script.json").write_text(json.dumps(SCRIPT))
    return cap


def cli(*args):
    return [sys.executable, "-m", "capsoryn", *args]


def wait_for(pred, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def test_checkpoint_per_step_and_ranges():
    cap = make()
    assert run(cap, sandbox_kind="unsafe-local").status == "completed"
    cps = checkpoint.list_all(cap)
    assert [c["id"] for c in cps] == [f"cp-{i:04d}" for i in range(1, 7)]
    events = cap.events.read()
    nxt = 0
    for i, cp in enumerate(cps):
        assert errors("checkpoint", cp) == []
        assert cp["parent"] == (cps[i - 1]["id"] if i else None)
        assert cp["events"]["from"] == nxt
        rng = [e["hash"] for e in events if cp["events"]["from"] <= e["seq"] <= cp["events"]["to"]]
        assert cp["event_root"] == merkle_root(rng)
        nxt = cp["events"]["to"] + 1
    assert cps[-1]["workspace_commit"] == git(cap.workspace, "rev-parse", "HEAD")
    assert cap.manifest["head"] == "cp-0006"


def test_restore_then_resume():
    cap = make()
    run(cap, sandbox_kind="unsafe-local")
    cp2 = checkpoint.load(cap, "cp-0002")  # after a.txt only
    checkpoint.restore(cap, "cp-0002")
    assert (cap.workspace / "a.txt").exists() and not (cap.workspace / "b.txt").exists()
    assert len(cap.transcript()) == cp2["transcript_len"]
    assert cap.manifest["status"] == "paused" and cap.manifest["head"] == "cp-0002"
    assert (cap.root / "checkpoints" / "cp-0006.json").exists()  # history kept
    r = run(cap, sandbox_kind="unsafe-local")
    assert r.status == "completed"
    assert checkpoint.load(cap, "cp-0007")["parent"] == "cp-0002"
    assert cap.validate() == [] and cap.events.verify().ok


def test_recover_from_dirty_state():
    cap = make()
    run(cap, sandbox_kind="unsafe-local", max_steps=2)
    # simulate a step that died half-way: stray file, dangling assistant message
    (cap.workspace / "junk.txt").write_text("x")
    cap.add_message({"role": "assistant", "content": [],
                     "tool_calls": [{"id": "x", "name": "list_files", "arguments": {}}]})
    cap.update_manifest(status="running")
    seen = []
    r = run(cap, sandbox_kind="unsafe-local", on_event=seen.append)
    assert r.status == "completed"
    rec = [e for e in seen if e["type"] == "recover"]
    assert rec and rec[0]["data"]["dropped_messages"] == 1 and rec[0]["data"]["workspace_dirty"]
    assert not (cap.workspace / "junk.txt").exists()


def test_orphan_checkpoint_file_removed():
    cap = make()
    run(cap, sandbox_kind="unsafe-local", max_steps=1)
    (cap.root / "checkpoints" / "cp-0099.json").write_text("{}")
    with cap.lock():
        assert checkpoint.recover_if_needed(cap).orphans_removed == 1


@pytest.mark.parametrize("trial", range(10))
def test_kill9_anywhere_then_resume(trial):
    cap = make(f"kill{trial}")
    p = subprocess.Popen(cli("run", cap.root.name, "--sandbox", "unsafe-local", "-q"),
                         start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert wait_for(lambda: len(cap.events.read()) >= 3)
    time.sleep(random.uniform(0, 0.7))
    os.killpg(p.pid, signal.SIGKILL)
    p.wait()
    if cap.manifest["status"] == "completed":  # finished before the kill landed
        return
    r = subprocess.run(cli("resume", cap.root.name, "--sandbox", "unsafe-local", "-q"),
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert cap.manifest["status"] == "completed"
    assert cap.validate() == [] and cap.events.verify().ok


def test_pause_from_another_process_then_resume():
    cap = make("pausable")
    p = subprocess.Popen(cli("run", "pausable", "--sandbox", "unsafe-local", "-q"),
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert wait_for(lambda: any(e["type"] == "run_started" for e in cap.events.read()))
    r = subprocess.run(cli("pause", "pausable"), capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    p.wait(timeout=30)
    assert cap.manifest["status"] in ("paused", "completed")  # tiny race: may finish first
    if cap.manifest["status"] == "paused":
        assert run(cap, sandbox_kind="unsafe-local").status == "completed"


def test_pause_when_not_running():
    make("idle")
    r = subprocess.run(cli("pause", "idle"), capture_output=True, text=True)
    assert r.returncode == 1 and "not running" in r.stderr


def test_token_budget_is_per_capsule():
    cap = make("budget")
    t = cap.task
    t["budget"] = {"max_tokens": 60}
    cap._write_json("task.json", t)
    r1 = run(cap, sandbox_kind="unsafe-local")
    assert r1.status == "budget_exceeded"
    r2 = run(cap, sandbox_kind="unsafe-local")
    assert r2.status == "budget_exceeded" and r2.steps == 0  # earlier usage counts


@pytest.mark.docker
def test_kill9_docker_cleans_orphan_container():
    cap = make("dockerkill")
    cid = cap.manifest["capsule_id"]
    p = subprocess.Popen(cli("run", "dockerkill", "-q"), start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def containers():
        out = subprocess.run(["docker", "ps", "-q", "--filter", f"label=sh.capsoryn.capsule={cid}"],
                             capture_output=True, text=True).stdout
        return out.split()

    assert wait_for(containers, timeout=60)
    assert wait_for(lambda: any(e["type"] == "tool_call" for e in cap.events.read()), timeout=60)
    os.killpg(p.pid, signal.SIGKILL)
    p.wait()
    assert containers()  # left behind by the dead process
    r = subprocess.run(cli("resume", "dockerkill", "-q"), capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert containers() == []
    assert cap.manifest["status"] == "completed"



@pytest.mark.docker
def test_sandbox_killed_mid_run_pauses_then_resume_redoes_the_step():
    cap = make("sandboxdies")
    cid = cap.manifest["capsule_id"]
    p = subprocess.Popen(cli("run", "sandboxdies", "-q"), start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)

    def containers():
        return subprocess.run(["docker", "ps", "-q", "--filter", f"label=sh.capsoryn.capsule={cid}"],
                              capture_output=True, text=True).stdout.split()

    # kill the container while the agent is inside a run_command (the sleep)
    assert wait_for(lambda: any(e["type"] == "tool_call" and e["data"]["name"] == "run_command"
                                for e in cap.events.read()), timeout=60)
    subprocess.run(["docker", "kill", *containers()], capture_output=True)
    p.wait(timeout=60)
    err = p.stderr.read()
    assert "Traceback" not in err
    assert cap.manifest["status"] == "paused"
    assert any(e["type"] == "error" and e["data"]["where"] == "sandbox" for e in cap.events.read())
    r = subprocess.run(cli("resume", "sandboxdies", "-q"), capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert cap.manifest["status"] == "completed"
    assert any(e["type"] == "recover" for e in cap.events.read())

def test_recover_clears_stale_git_locks():
    cap = make("locks")
    run(cap, sandbox_kind="unsafe-local", max_steps=2)
    g = cap.root / "workspace.git"
    for rel in ("index.lock", "HEAD.lock", "refs/heads/main.lock"):
        (g / rel).write_text("")
    cap.update_manifest(status="running")
    r = run(cap, sandbox_kind="unsafe-local")
    assert r.status == "completed", r.reason
    assert not list(g.rglob("*.lock"))


def test_crash_after_run_ended_does_not_run_the_task_again():
    cap = make("endcrash")
    assert run(cap, sandbox_kind="unsafe-local").status == "completed"
    calls = sum(1 for e in cap.events.read() if e["type"] == "model_call")
    cap.update_manifest(status="running")  # killed after run_ended, before the manifest update
    with pytest.raises(Exception, match="already completed"):
        run(cap, sandbox_kind="unsafe-local")
    assert cap.manifest["status"] == "completed"
    assert sum(1 for e in cap.events.read() if e["type"] == "model_call") == calls  # nothing paid twice
