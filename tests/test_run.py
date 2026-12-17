import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from capsoryn.agent import run
from capsoryn.capsule import Capsule
from capsoryn.cli import app
from capsoryn.gateway import to_openai_messages

EX = Path(__file__).parent.parent / "examples" / "add-feature"


def make_example(name="demo"):
    cap = Capsule.create(name, json.loads((EX / "task.json").read_text()),
                         "fake:fake-script.json")
    shutil.copyfile(EX / "fake-script.json", cap.root / "fake-script.json")
    return cap


def check_completed(cap, r):
    assert r.status == "completed", r.reason
    assert r.acceptance_passed is True
    assert (cap.workspace / "calc.py").exists()
    assert cap.manifest["status"] == "completed"
    assert cap.validate() == []
    types = [e["type"] for e in cap.events.read()]
    assert types[:3] == ["capsule_created", "checkpoint", "run_started"]
    assert types.count("checkpoint") == 6  # initial + one per step
    assert types[-2:] == ["acceptance", "run_ended"]
    # every tool_call is followed by its tool_result before the next model call
    assert types.count("tool_call") == types.count("tool_result") == 5


def test_run_unsafe_local():
    cap = make_example()
    check_completed(cap, run(cap, sandbox_kind="unsafe-local"))


@pytest.mark.docker
def test_run_docker():
    cap = make_example("dockerdemo")
    check_completed(cap, run(cap, sandbox_kind="docker"))


def test_completed_capsule_refuses_rerun():
    cap = make_example()
    run(cap, sandbox_kind="unsafe-local")
    with pytest.raises(Exception, match="already completed"):
        run(cap, sandbox_kind="unsafe-local")


def test_step_budget_pauses():
    cap = make_example()
    r = run(cap, sandbox_kind="unsafe-local", max_steps=2)
    assert r.status == "budget_exceeded"
    assert cap.manifest["status"] == "paused"
    # continuing picks up from the transcript: fake model resumes at step 3
    r2 = run(cap, sandbox_kind="unsafe-local")
    assert r2.status == "completed" and r2.steps == 3


def test_failed_acceptance():
    cap = Capsule.create("failing", {"goal": "x", "acceptance": {"command": "exit 3"}}, "fake")
    r = run(cap, sandbox_kind="unsafe-local")
    assert r.status == "failed" and r.acceptance_passed is False
    assert cap.manifest["status"] == "failed"


def test_openai_conversion_roundtrip_shape():
    cap = make_example()
    run(cap, sandbox_kind="unsafe-local")
    msgs = to_openai_messages(cap.transcript())
    assert msgs[0]["role"] == "system"
    a = next(m for m in msgs if m.get("tool_calls"))
    assert isinstance(a["tool_calls"][0]["function"]["arguments"], str)
    t = next(m for m in msgs if m["role"] == "tool")
    assert t["tool_call_id"] == a["tool_calls"][0]["id"]


def test_cli_end_to_end():
    r = CliRunner()
    res = r.invoke(app, ["new", "clidemo", "--task", str(EX / "task.json"),
                         "--script", str(EX / "fake-script.json")])
    assert res.exit_code == 0, res.output
    res = r.invoke(app, ["run", "clidemo", "--sandbox", "unsafe-local"])
    assert res.exit_code == 0, res.output
    assert "completed" in res.output
    for cmd in (["validate", "clidemo"], ["verify", "clidemo"], ["ls"], ["show", "clidemo"]):
        res = r.invoke(app, cmd)
        assert res.exit_code == 0, (cmd, res.output)
    # tamper -> verify fails
    p = Capsule.open("clidemo").root / "events.jsonl"
    p.write_text(p.read_text().replace("calc.py", "calx.py", 1))
    assert r.invoke(app, ["verify", "clidemo"]).exit_code == 1
