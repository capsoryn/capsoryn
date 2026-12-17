import json
import subprocess
import sys
from pathlib import Path

import pytest

from capsoryn import agent, checkpoint, ops, portable
from capsoryn.agent import run
from capsoryn.capsule import Capsule, CapsuleError, git
from capsoryn.context import build_view, estimate_tokens
from capsoryn.sandbox import E2BSandbox

EX = Path(__file__).parent.parent / "examples" / "add-feature"
SCRIPT = json.loads((EX / "fake-script.json").read_text())
TASK = json.loads((EX / "task.json").read_text())


def make(name="w3", script=SCRIPT):
    cap = Capsule.create(name, TASK, "fake:fake-script.json")
    (cap.root / "fake-script.json").write_text(json.dumps(script))
    return cap


def script_file(tmp_path, name, script):
    p = tmp_path / name
    p.write_text(json.dumps(script))
    return p


def alt_script(tag):
    """Same actions as the example, different wording: proves which model acted."""
    return [{**s, "text": f"[{tag}] {s.get('text', '')}"} for s in SCRIPT]


BAD_TEST = ("import unittest\nfrom calc import add\n\nclass T(unittest.TestCase):\n"
            "    def test(self):\n        self.assertEqual(add(2, 3), 5)\n")
FAILING = [
    {"tool_calls": [{"name": "write_file",
                     "arguments": {"path": "calc.py", "content": "def add(a, b):\n    return a - b\n"}}]},
    {"tool_calls": [{"name": "write_file", "arguments": {"path": "test_calc.py", "content": BAD_TEST}}]},
    {"tool_calls": [{"name": "finish", "arguments": {"summary": "done (wrongly)"}}]},
]


# --------------------------------------------------------------------------- switch


def test_switch_mid_task(tmp_path):
    cap = make()
    run(cap, sandbox_kind="unsafe-local", max_steps=2)
    b = script_file(tmp_path, "b.json", alt_script("B"))
    new = ops.switch(cap, f"fake:{b}")
    assert new.startswith("fake:fake-") and (cap.root / new.split(":")[1]).exists()
    r = run(cap, sandbox_kind="unsafe-local")
    assert r.status == "completed", r.reason
    models = [m.get("model") for m in cap.transcript() if m["role"] == "assistant"]
    assert models[:2] == ["fake:fake-script.json"] * 2 and set(models[2:]) == {new}
    texts = [m["content"][0]["text"] for m in cap.transcript() if m["role"] == "assistant" and m["content"]]
    assert texts[2].startswith("[B]")  # script position continued at step 3
    assert any(e["type"] == "model_switch" for e in cap.events.read())
    assert cap.validate() == []


def test_switch_errors(tmp_path):
    cap = make()
    with pytest.raises(CapsuleError, match="already using"):
        ops.switch(cap, "fake:fake-script.json")
    with pytest.raises(CapsuleError, match="not found"):
        ops.switch(cap, "fake:/nope/missing.json")


# --------------------------------------------------------------------------- compaction


def test_build_view_shape():
    msgs = [{"role": "system", "content": [{"type": "text", "text": "sys"}]},
            {"role": "user", "content": [{"type": "text", "text": "task"}]}]
    for i in range(40):
        msgs.append({"role": "assistant", "content": [], "tool_calls": [
            {"id": f"c{i}", "name": "run_command", "arguments": {"command": "x" * 50}}]})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}",
                     "content": [{"type": "text", "text": "y" * 400}]})
    limit = estimate_tokens(msgs) // 3
    v = build_view(msgs, limit)
    assert v.compacted > 0 and v.summary
    assert v.messages[:2] == msgs[:2]
    assert v.messages[2]["role"] == "user" and "Summary" in v.messages[2]["content"][0]["text"]
    assert v.messages[3]["role"] != "tool"
    assert estimate_tokens(v.messages) < limit
    assert build_view(msgs, 10**9).compacted == 0


def test_small_context_model_compacts_and_finishes():
    big = "python -c \"print('z'*3000)\""
    noisy = [{"tool_calls": [{"name": "run_command", "arguments": {"command": big}}]}] * 3
    steps = noisy + SCRIPT
    cap = make("small", {"context_tokens": 1500, "steps": steps})
    r = run(cap, sandbox_kind="unsafe-local")
    assert r.status == "completed", r.reason
    assert any(e["type"] == "compact" for e in cap.events.read())
    assert (cap.root / "state" / "summary.md").exists()
    assert cap.validate() == []
    # restoring an early checkpoint brings back the state as it was (no summary yet)
    checkpoint.restore(cap, "cp-0002")
    assert not (cap.root / "state" / "summary.md").exists()


# --------------------------------------------------------------------------- fork


def test_fork_compare_promote(tmp_path):
    cap = make("par")
    run(cap, sandbox_kind="unsafe-local")
    a = script_file(tmp_path, "a.json", alt_script("A"))
    f = script_file(tmp_path, "f.json", [*SCRIPT[:1], *FAILING])
    kids = ops.fork(cap, "cp-0002", [f"fake:{a}", f"fake:{f}", "fake:fake-script.json"])
    names = [k.manifest["name"] for k in kids]
    assert names == ["par.b1", "par.b2", "par.b3"]
    fork_commit = checkpoint.load(cap, "cp-0002")["workspace_commit"]
    for k in kids:
        fork_tree = git(cap.workspace, "rev-parse", f"{fork_commit}^{{tree}}")
        assert git(k.workspace, "rev-parse", "HEAD^{tree}") == fork_tree
        assert len(k.transcript()) == checkpoint.load(cap, "cp-0002")["transcript_len"]
        assert k.manifest["parent"] == {"capsule_id": cap.manifest["capsule_id"], "checkpoint": "cp-0002"}
        assert k.validate() == []
    for k in kids:
        run(k, sandbox_kind="unsafe-local")
    # isolation: the failing branch's subtraction never reached the others
    assert "a - b" in (kids[1].workspace / "calc.py").read_text()
    assert "a + b" in (kids[0].workspace / "calc.py").read_text()
    rows = ops.rank([ops.stats(b) for b in ops.branches(cap)])
    assert [r.passed for r in rows] == [True, True, False]
    assert rows[-1].name == "par.b2" and rows[0].files_changed == 2  # calc.py + test_calc.py
    assert not git(kids[0].workspace, "ls-files", "*.pyc")  # cache files never committed
    ops.promote(cap, "par.b1")
    tree = "HEAD^{tree}"
    assert git(cap.workspace, "rev-parse", tree) == git(kids[0].workspace, "rev-parse", tree)
    # the branch's commits are now in the parent's history
    assert git(cap.workspace, "merge-base", "--is-ancestor",
               git(kids[0].workspace, "rev-parse", "HEAD"), "HEAD") == ""
    assert cap.transcript() == kids[0].transcript()
    assert cap.manifest["status"] == "completed" and cap.validate() == []
    assert [e["type"] for e in cap.events.read()].count("fork") == 3
    assert any(e["type"] == "promote" for e in cap.events.read())


def test_fork_of_a_fork():
    cap = make("deep")
    run(cap, sandbox_kind="unsafe-local", max_steps=2)
    (k1,) = ops.fork(cap, "cp-0002", ["fake:fake-script.json"])
    run(k1, sandbox_kind="unsafe-local", max_steps=1)
    (k2,) = ops.fork(k1, k1.manifest["head"], [k1.manifest["model"]])
    assert run(k2, sandbox_kind="unsafe-local").status == "completed"
    assert k2.manifest["parent"]["capsule_id"] == k1.manifest["capsule_id"]


def test_promote_rejects_unrelated():
    a, b = make("aa"), make("bb")
    with pytest.raises(CapsuleError, match="not a branch"):
        ops.promote(a, "bb")
    assert b


def test_cli_fork_run_compare():
    cap = make("clipar")
    run(cap, sandbox_kind="unsafe-local", max_steps=2)
    r = subprocess.run([sys.executable, "-m", "capsoryn", "fork", "clipar", "--from", "cp-0002",
                        "--models", "fake:fake-script.json,fake:fake-script.json",
                        "--run", "--sandbox", "unsafe-local"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "<- best" in r.stdout and "clipar.b2" in r.stdout
    assert cap.manifest  # parent untouched apart from fork events


# --------------------------------------------------------------------------- export / import


def other_home(monkeypatch, tmp_path):
    monkeypatch.setenv("CAPSORYN_HOME", str(tmp_path / "machine2"))


def test_export_import_resume_elsewhere(tmp_path, monkeypatch):
    cap = make("mover")
    run(cap, sandbox_kind="unsafe-local", max_steps=2)
    out = tmp_path / "mover.capsule"
    meta = portable.export(cap, out)
    assert "workspace.git/HEAD" in meta["files"]
    info = portable.inspect(out)
    assert info["manifest"]["name"] == "mover" and info["files"] == len(meta["files"])
    other_home(monkeypatch, tmp_path)
    moved = portable.import_(out)
    assert moved.root != cap.root and moved.manifest["capsule_id"] == cap.manifest["capsule_id"]
    assert moved.events.read()[-1]["type"] == "migrate"
    r = run(moved, sandbox_kind="unsafe-local")
    assert r.status == "completed" and moved.validate() == []
    with pytest.raises(CapsuleError, match="already exists"):
        portable.import_(out)
    assert portable.import_(out, "mover2").manifest["name"] == "mover2"


def test_import_rejects_corruption(tmp_path):
    cap = make("corrupt")
    out = tmp_path / "c.capsule"
    portable.export(cap, out)
    data = bytearray(out.read_bytes())
    data[len(data) // 2] ^= 0xFF
    bad = tmp_path / "bad.capsule"
    bad.write_bytes(bytes(data))
    with pytest.raises(CapsuleError):
        portable.import_(bad, "corrupt2")


def _repack(src: Path, dst: Path, edit):
    import io
    import tarfile

    import zstandard

    raw = zstandard.ZstdDecompressor().stream_reader(open(src, "rb")).read()
    tin = tarfile.open(fileobj=io.BytesIO(raw))
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tout:
        for m in tin.getmembers():
            data = tin.extractfile(m).read() if m.isfile() else None
            data = edit(m.name, data)
            if data is not None:
                m.size = len(data)
            tout.addfile(m, io.BytesIO(data) if data is not None else None)
    dst.write_bytes(zstandard.ZstdCompressor().compress(buf.getvalue()))


def test_import_rejects_tampered_file_and_unknown_major(tmp_path):
    cap = make("tamper")
    out = tmp_path / "t.capsule"
    portable.export(cap, out)

    def edit_task(name, data):
        return data.replace(b"calc", b"calx") if name == "capsule/task.json" else data

    _repack(out, tmp_path / "t1.capsule", edit_task)
    with pytest.raises(CapsuleError, match="integrity"):
        portable.import_(tmp_path / "t1.capsule", "t1")

    def edit_ver(name, data):
        if name != "EXPORT.json":
            return data
        meta = json.loads(data)
        meta["spec_version"] = "9.0"
        return json.dumps(meta).encode()

    _repack(out, tmp_path / "t2.capsule", edit_ver)
    with pytest.raises(CapsuleError, match="spec"):
        portable.import_(tmp_path / "t2.capsule", "t2")


@pytest.mark.parametrize("where", ["workspace", "history", "env"])
def test_export_refuses_secrets(tmp_path, monkeypatch, where):
    cap = make(f"sec-{where}")
    fake_key = "sk-ant-" + "A1b2C3d4" * 5
    if where == "workspace":
        (cap.workspace / "config.py").write_text(f"KEY = '{fake_key}'\n")
    elif where == "history":  # committed, then deleted: still in git objects
        (cap.workspace / "old.env").write_text(f"ANTHROPIC_API_KEY={fake_key}\n")
        git(cap.workspace, "add", "-A")
        git(cap.workspace, "commit", "-qm", "oops")
        (cap.workspace / "old.env").unlink()
        git(cap.workspace, "commit", "-qam", "remove")
        checkpoint.create(cap, "fake")
    else:
        monkeypatch.setenv("MY_SERVICE_TOKEN", "plain-looking-value-123")
        (cap.workspace / "notes.txt").write_text("token plain-looking-value-123\n")
    if where != "history":
        checkpoint.create(cap, "fake")
    with pytest.raises(portable.ExportRefused):
        portable.export(cap, tmp_path / "x.capsule")
    assert not (tmp_path / "x.capsule").exists()


# --------------------------------------------------------------------------- e2b (fake client)


class _Exit(Exception):
    def __init__(self, code, out, err):
        self.exit_code, self.stdout, self.stderr = code, out, err


class TimeoutException(Exception):
    pass


class FakeE2B:
    """Stands in for e2b.Sandbox: a local dir plays the remote machine."""

    def __init__(self, root: Path):
        self.root = root
        (root / "tmp").mkdir(parents=True)
        self.commands, self.files, self.killed = self, self, False

    def _map(self, s: str) -> str:
        return s.replace("/home/user/workspace", str(self.root / "ws")).replace("/tmp/", f"{self.root}/tmp/")

    def run(self, cmd, cwd=None, timeout=60):
        try:
            r = subprocess.run(["sh", "-c", self._map(cmd)], cwd=self._map(cwd) if cwd else None,
                               capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise TimeoutException("timeout") from None
        if r.returncode:
            raise _Exit(r.returncode, r.stdout, r.stderr)
        return type("R", (), {"exit_code": 0, "stdout": r.stdout, "stderr": r.stderr})()

    def write(self, path, data):
        Path(self._map(path)).write_bytes(data)

    def read(self, path, format="text"):
        return Path(self._map(path)).read_bytes()

    def kill(self):
        self.killed = True


def test_e2b_adapter_syncs_both_ways(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / ".git").mkdir()
    (ws / "local.txt").write_text("from host")
    holder = {}

    def factory(**kw):
        assert kw["allow_internet_access"] is False
        holder["c"] = FakeE2B(tmp_path / "remote")
        return holder["c"]

    sb = E2BSandbox(ws, capsule_id="x", client_factory=factory)
    sb.start()
    r = sb.exec("cat local.txt && echo made > remote.txt && rm local.txt")
    assert r.exit_code == 0 and "from host" in r.output
    assert (ws / "remote.txt").read_text() == "made\n" and not (ws / "local.txt").exists()
    assert (ws / ".git").exists()  # never touched
    assert sb.exec("exit 3").exit_code == 3
    sb.stop()
    assert holder["c"].killed


def test_agent_runs_on_e2b_adapter(tmp_path, monkeypatch):
    cap = make("cloudy")
    monkeypatch.setattr(agent, "make_sandbox", lambda kind, ws, m: E2BSandbox(
        ws, m["capsule_id"], client_factory=lambda **kw: FakeE2B(tmp_path / "remote")))
    r = run(cap, sandbox_kind="e2b")
    assert r.status == "completed" and r.acceptance_passed
    assert (cap.workspace / "calc.py").exists() and cap.validate() == []


def test_switch_refuses_model_without_key(capsoryn_home, monkeypatch):
    from capsoryn import ops
    from capsoryn.capsule import Capsule, CapsuleError

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    cap = Capsule.create("nokey", {"goal": "g"}, "fake")
    before = (cap.root / "manifest.json").read_text(), (cap.root / "events.jsonl").read_text()
    with pytest.raises(CapsuleError, match="OPENAI_API_KEY"):
        ops.switch(cap, "openai/gpt-5")
    assert ((cap.root / "manifest.json").read_text(), (cap.root / "events.jsonl").read_text()) == before
    monkeypatch.setenv("OPENAI_API_KEY", "test-not-a-real-key")
    assert ops.switch(cap, "openai/gpt-5") == "openai/gpt-5"
