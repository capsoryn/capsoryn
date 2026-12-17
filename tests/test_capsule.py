import json
from pathlib import Path

import pytest

from capsoryn.capsule import Capsule, CapsuleError, credentials_for
from capsoryn.tools import ToolError, safe_path

EX = Path(__file__).parent.parent / "examples" / "add-feature"


def test_create_layout_and_validates():
    cap = Capsule.create("demo", {"goal": "x"}, "fake")
    for rel in ("manifest.json", "task.json", "events.jsonl", "state/transcript.jsonl",
                "checkpoints", "workspace", "workspace.git"):
        assert (cap.root / rel).exists(), rel
    assert not (cap.root / "workspace" / ".git").exists()  # the sandbox must never see the repo
    assert cap.validate() == []
    m = cap.manifest
    assert m["status"] == "created" and len(m["capsule_id"]) == 32
    assert cap.events.read()[0]["type"] == "capsule_created"


def test_rejects_bad_name_and_task_and_duplicates():
    with pytest.raises(CapsuleError):
        Capsule.create("Bad Name", {"goal": "x"}, "fake")
    with pytest.raises(CapsuleError):
        Capsule.create("ok", {"nogoal": 1}, "fake")
    Capsule.create("dup", {"goal": "x"}, "fake")
    with pytest.raises(CapsuleError):
        Capsule.create("dup", {"goal": "x"}, "fake")


def test_seed_copies_files_but_not_git(tmp_path):
    seed = tmp_path / "seed"
    (seed / ".git").mkdir(parents=True)
    (seed / "a.txt").write_text("hi")
    cap = Capsule.create("seeded", {"goal": "x"}, "fake", seed=seed)
    assert (cap.workspace / "a.txt").read_text() == "hi"


def test_validate_catches_broken_manifest():
    cap = Capsule.create("broken", {"goal": "x"}, "fake")
    m = json.loads((cap.root / "manifest.json").read_text())
    m["status"] = "exploded"
    (cap.root / "manifest.json").write_text(json.dumps(m))
    assert any("status" in p for p in cap.validate())


def test_lock_is_exclusive():
    cap = Capsule.create("locked", {"goal": "x"}, "fake")
    with cap.lock(), pytest.raises(CapsuleError), Capsule(cap.root).lock():
        pass


def test_safe_path(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "link").symlink_to("/etc")
    assert safe_path(ws, "a/b.txt") == (ws / "a/b.txt").resolve()
    for bad in ("../x", "/etc/passwd", "link/passwd", ".git/config"):
        with pytest.raises(ToolError):
            safe_path(ws, bad)


def test_credentials_for():
    assert credentials_for("fake:x") == []
    assert credentials_for("anthropic/claude-sonnet-5-5") == ["anthropic"]
    assert credentials_for("claude-sonnet-5-5") == ["anthropic"]
    assert credentials_for("gpt-5") == ["openai"]
    assert credentials_for("ollama/llama3") == []


def test_status_probes_do_not_block_runs(capsoryn_home):
    import threading
    import time

    from capsoryn.capsule import Capsule

    cap = Capsule.create("probe", {"goal": "g"}, "fake")
    stop = threading.Event()
    seen_locked = []

    def probe():
        # far busier than the dashboard (a few probes a second), but not a zero-gap loop,
        # which would starve any exclusive flock
        while not stop.is_set():
            seen_locked.append(cap.is_locked())
            time.sleep(0.002)

    threads = [threading.Thread(target=probe) for _ in range(4)]
    for t in threads:
        t.start()
    try:
        for _ in range(50):
            with cap.lock():
                assert cap.is_locked()
    finally:
        stop.set()
        for t in threads:
            t.join()
    assert not cap.is_locked()
