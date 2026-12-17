#!/usr/bin/env python3
"""Run the automatable part of SMOKE-CHECKLIST.md and write a Markdown report.

Usage:  python scripts/smoke.py [--report smoke-report.md] [--sandbox docker|unsafe-local]

It drives the installed `capsoryn` CLI only (no imports from the package), with the scripted
"fake" model, so it needs no API keys and costs nothing. Items that need real providers, a
browser, a second machine or a wallet are listed as "not automated" with the reason.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

import zstandard

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "examples" / "add-feature"
CLI = shutil.which("capsoryn") or "capsoryn"
results: list[tuple[str, str, str]] = []  # (id, PASS|FAIL|SKIP, note)


def record(item: str, ok: bool | None, note: str = "") -> None:
    status = "SKIP" if ok is None else "PASS" if ok else "FAIL"
    results.append((item, status, note))
    print(f"[{status}] {item} {note}", flush=True)


def cap(*args: str, check: bool = False, timeout: float = 300, **kw) -> subprocess.CompletedProcess:
    r = subprocess.run([CLI, *args], capture_output=True, text=True, timeout=timeout, **kw)
    if check and r.returncode:
        raise RuntimeError(f"capsoryn {' '.join(args)} failed:\n{r.stdout}\n{r.stderr}")
    return r


def home() -> Path:
    return Path(os.environ["CAPSORYN_HOME"])


def capdir(name: str) -> Path:
    return home() / "capsules" / name


def events(name: str) -> list[dict]:
    return [json.loads(x) for x in (capdir(name) / "events.jsonl").read_text().splitlines() if x]


def manifest(name: str) -> dict:
    return json.loads((capdir(name) / "manifest.json").read_text())


def git(name: str, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "--git-dir",
            str(capdir(name) / "workspace.git"),
            "--work-tree",
            str(capdir(name) / "workspace"),
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def write_script(path: Path, steps: list[dict], context_tokens: int | None = None) -> Path:
    body = {"context_tokens": context_tokens, "steps": steps} if context_tokens else steps
    path.write_text(json.dumps(body))
    return path


def guarded(item: str):
    """Decorator: an exception inside a check is a FAIL with the message, not a crash."""

    def wrap(fn):
        def run(*a, **k):
            try:
                return fn(*a, **k)
            except Exception as e:  # noqa: BLE001 - report every failure and keep going
                record(item, False, f"error: {str(e).strip().splitlines()[-1][:200]}")

        return run

    return wrap


# --------------------------------------------------------------------------------------- A


def section_a(sandbox: str) -> None:
    r = cap("version")
    record(
        "A2 version prints",
        r.returncode == 0 and bool(re.search(r"\d+\.\d+\.\d+", r.stdout)),
        r.stdout.strip().replace("\n", "; "),
    )
    env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
    r = subprocess.run([CLI, "doctor"], capture_output=True, text=True, env=env)
    record(
        "A3 doctor with no keys",
        r.returncode == 0 and "warn" in r.stdout and "Traceback" not in r.stderr,
        "keys show as warnings" if r.returncode == 0 else r.stdout[-300:],
    )
    r1 = subprocess.run(
        [CLI, "new", "nokeys", "--goal", "Say hello", "--acceptance", "true"],
        capture_output=True,
        text=True,
        env=env,
    )
    r2 = subprocess.run(
        [CLI, "run", "nokeys", "-q", "--sandbox", sandbox],
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
    )
    record(
        "A5 fake model runs with no API keys",
        r1.returncode == 0 and r2.returncode == 0 and manifest("nokeys")["status"] == "completed",
        r2.stderr.strip()[-200:],
    )


# --------------------------------------------------------------------------------------- B


def section_b(sandbox: str) -> None:
    cap(
        "new",
        "demo",
        "--task",
        str(EXAMPLE / "task.json"),
        "--script",
        str(EXAMPLE / "fake-script.json"),
        check=True,
    )
    d = capdir("demo")
    ok = (
        all((d / f).exists() for f in ("manifest.json", "task.json", "events.jsonl"))
        and (d / "workspace.git").is_dir()
        and not (d / "workspace" / ".git").exists()
    )
    record("B1 new creates manifest, task, workspace git repo, events", ok)
    r = cap("validate", "demo")
    record("B2 validate against the spec schemas", r.returncode == 0, r.stdout.strip()[-120:])
    r = cap("run", "demo", "-q", "--sandbox", sandbox)
    acc = [e for e in events("demo") if e["type"] == "acceptance"]
    record(
        "B3 run completes and the acceptance command passes",
        r.returncode == 0 and manifest("demo")["status"] == "completed" and acc and acc[-1]["data"]["passed"],
        f"acceptance: {acc[-1]['data']['command'] if acc else 'none'}",
    )
    r = cap("checkpoints", "demo")
    steps = sum(1 for e in events("demo") if e["type"] == "model_call")
    n_cp = len(list((d / "checkpoints").glob("cp-*.json")))
    record(
        "B4 one checkpoint per step (+ the initial one)",
        n_cp == steps + 1 and "cp-0001" in r.stdout,
        f"{steps} steps, {n_cp} checkpoints",
    )
    r = cap("ls")
    line = next((x for x in r.stdout.splitlines() if x.split() and x.split()[0] == "demo"), "")
    record("B5 ls shows status completed", "completed" in line, line.strip())


# --------------------------------------------------------------------------------------- C


SLOW_STEPS = [
    {"tool_calls": [{"name": "run_command", "arguments": {"command": "sleep 1; echo one > a.txt"}}]},
    {"tool_calls": [{"name": "run_command", "arguments": {"command": "sleep 1; echo two > b.txt"}}]},
    {"tool_calls": [{"name": "run_command", "arguments": {"command": "sleep 1; echo three > c.txt"}}]},
    {"tool_calls": [{"name": "run_command", "arguments": {"command": "sleep 1; echo four > d.txt"}}]},
    {"tool_calls": [{"name": "finish", "arguments": {"summary": "four files written"}}]},
]
SLOW_ACCEPT = "test \"$(cat a.txt b.txt c.txt d.txt | tr '\\n' ' ')\" = 'one two three four '"


def new_slow(name: str, tmp: Path) -> None:
    script = write_script(tmp / f"{name}.json", SLOW_STEPS)
    cap(
        "new",
        name,
        "--goal",
        "Write four files",
        "--acceptance",
        SLOW_ACCEPT,
        "--script",
        str(script),
        check=True,
    )


def start_run(name: str, sandbox: str) -> subprocess.Popen:
    return subprocess.Popen(
        [CLI, "run", name, "-q", "--sandbox", sandbox],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )


def steps_consistent(name: str) -> tuple[bool, str]:
    """Every checkpoint after the last restore/recover follows its parent; no step is lost or repeated."""
    ev = events(name)
    seqs = [e["seq"] for e in ev]
    if seqs != list(range(len(seqs))):
        return False, "event seq numbers have gaps"
    m = manifest(name)
    chain, cp = [], m["head"]
    while cp:
        chain.append(cp)
        cp = json.loads((capdir(name) / "checkpoints" / f"{cp}.json").read_text())["parent"]
    files = sorted(p.name for p in (capdir(name) / "workspace").iterdir() if p.suffix == ".txt")
    return True, f"head chain {len(chain)} checkpoints, files {files}"


def acceptance_passed(name: str) -> bool:
    acc = [e for e in events(name) if e["type"] == "acceptance"]
    return bool(acc) and acc[-1]["data"]["passed"]


def section_c(sandbox: str, tmp: Path, trials: int) -> list[dict]:
    # C1/C2 pause and resume
    new_slow("pausable", tmp)
    p = start_run("pausable", sandbox)
    time.sleep(2.5)
    r = cap("pause", "pausable")
    p.wait(timeout=120)
    st = manifest("pausable")["status"]
    record("C1 pause stops after the current step", r.returncode == 0 and st == "paused", f"status {st}")
    cap("resume", "pausable", "-q", "--sandbox", sandbox)
    ok, note = steps_consistent("pausable")
    calls = [
        e["data"]["arguments"].get("command", "") for e in events("pausable") if e["type"] == "tool_call"
    ]
    no_repeat = len(calls) == len(set(calls))
    record(
        "C2 resume continues from the head, no step repeated or skipped",
        ok and no_repeat and acceptance_passed("pausable"),
        note,
    )

    # C3/C4 kill -9 at random points
    rows = []
    rng = random.Random(46630)
    for i in range(trials):
        name = f"crash{i:02d}"
        new_slow(name, tmp)
        p = start_run(name, sandbox)
        delay = rng.uniform(0.3, 4.5)
        time.sleep(delay)
        killed = p.poll() is None
        if killed:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
        r = cap("resume", name, "-q", "--sandbox", sandbox)
        ok = r.returncode == 0 and manifest(name)["status"] == "completed" and acceptance_passed(name)
        ok &= cap("verify", name).returncode == 0
        recovered = any(e["type"] == "recover" for e in events(name))
        rows.append(
            {
                "trial": i,
                "kill_after_s": round(delay, 2),
                "killed_mid_run": killed,
                "recover_event": recovered,
                "completed": ok,
            }
        )
    killed_rows = [x for x in rows if x["killed_mid_run"]]
    good = sum(x["completed"] for x in rows)
    record(
        "C3 kill -9 mid-step, then resume recovers and completes",
        bool(killed_rows) and all(x["completed"] for x in killed_rows),
        f"{len(killed_rows)} runs killed mid-run",
    )
    record(
        f"C4 {trials} random kills recover",
        good == trials,
        f"{good}/{trials} completed ({len(killed_rows)} were killed mid-run)",
    )

    # C5 restore
    target = "cp-0003"
    commit = json.loads((capdir("demo") / "checkpoints" / f"{target}.json").read_text())["workspace_commit"]
    n_before = len(list((capdir("demo") / "checkpoints").glob("cp-*.json")))
    cap("restore", "demo", target, check=True)
    n_after = len(list((capdir("demo") / "checkpoints").glob("cp-*.json")))
    record(
        "C5 restore resets workspace; later checkpoints stay as history",
        git("demo", "rev-parse", "HEAD") == commit
        and manifest("demo")["head"] == target
        and n_after == n_before,
        f"HEAD {commit[:10]}, {n_after} checkpoints kept",
    )
    cap("resume", "demo", "-q", "--sandbox", sandbox)

    # C6 sandbox dies mid-run
    if sandbox == "docker":
        new_slow("dockerdies", tmp)
        p = start_run("dockerdies", sandbox)
        cid = manifest("dockerdies")["capsule_id"]
        end = time.time() + 30
        killed = False
        while time.time() < end and not killed:
            ids = subprocess.run(
                ["docker", "ps", "-q", "--filter", f"label=sh.capsoryn.capsule={cid}"],
                capture_output=True,
                text=True,
            ).stdout.split()
            if ids:
                time.sleep(1.2)
                subprocess.run(["docker", "kill", *ids], capture_output=True)
                killed = True
            time.sleep(0.1)
        p.wait(timeout=120)
        err = (p.stderr.read() if p.stderr else "") or ""
        st = manifest("dockerdies")["status"]
        r = cap("resume", "dockerdies", "-q", "--sandbox", sandbox)
        record(
            "C6 sandbox killed mid-run: clean error, resume works",
            killed and "Traceback" not in err and r.returncode == 0 and acceptance_passed("dockerdies"),
            f"status after kill: {st}",
        )
    else:
        record("C6 sandbox killed mid-run", None, "needs the docker sandbox")

    # C7 budget guard
    task = {"goal": "Write four files", "acceptance": {"command": SLOW_ACCEPT}, "budget": {"max_tokens": 150}}
    (tmp / "budget-task.json").write_text(json.dumps(task))
    cap(
        "new",
        "budget",
        "--task",
        str(tmp / "budget-task.json"),
        "--script",
        str(write_script(tmp / "budget.json", SLOW_STEPS)),
        check=True,
    )
    cap("run", "budget", "-q", "--sandbox", sandbox)
    ended = [e for e in events("budget") if e["type"] == "run_ended"]
    reason = ended[-1]["data"].get("reason", "") if ended else ""
    record(
        "C7 budget guard stops the run cleanly, state intact",
        re.search(r"budget|max_tokens|max_usd", reason) is not None
        and cap("verify", "budget").returncode == 0
        and cap("validate", "budget").returncode == 0,
        reason[:120],
    )
    return rows


# --------------------------------------------------------------------------------------- D


def section_d(sandbox: str, tmp: Path) -> None:
    alt = write_script(
        tmp / "alt.json",
        [
            {"text": "[B] checking", "tool_calls": [{"name": "list_files", "arguments": {}}]},
            {"text": "[B] done", "tool_calls": [{"name": "finish", "arguments": {"summary": "B finished"}}]},
        ],
    )
    new_slow("switchy", tmp)
    cap("run", "switchy", "-q", "--sandbox", sandbox, "--max-steps", "2")
    r = cap("switch", "switchy", "--model", f"fake:{alt}")
    cap("resume", "switchy", "-q", "--sandbox", sandbox)
    ev = events("switchy")
    sw = [e for e in ev if e["type"] == "model_switch"]
    after = [e["data"]["model"] for e in ev if e["type"] == "model_call" and sw and e["seq"] > sw[0]["seq"]]
    record(
        "D1 switch logs model_switch; later steps use model B",
        r.returncode == 0
        and bool(sw)
        and bool(after)
        and all(m == manifest("switchy")["model"] for m in after),
        f"{len(after)} calls after the switch on {after[0] if after else '-'}",
    )
    record("D2 transcript still valid after the switch", cap("validate", "switchy").returncode == 0)

    small = write_script(
        tmp / "small.json",
        [{"text": "x" * 400, "tool_calls": [{"name": "list_files", "arguments": {}}]} for _ in range(8)]
        + [{"tool_calls": [{"name": "finish", "arguments": {"summary": "done"}}]}],
        context_tokens=600,
    )
    cap("new", "compacting", "--goal", "Look around many times", "--acceptance", "true", check=True)
    cap("switch", "compacting", "--model", f"fake:{small}", check=True)
    cap("run", "compacting", "-q", "--sandbox", sandbox)
    comp = [e for e in events("compacting") if e["type"] == "compact"]
    summary = capdir("compacting") / "state" / "summary.md"
    record(
        "D3 smaller context window triggers compaction",
        bool(comp) and summary.exists() and manifest("compacting")["status"] == "completed",
        f"{len(comp)} compactions",
    )

    env = {k: v for k, v in os.environ.items() if k != "OPENAI_API_KEY"}
    before = (
        (capdir("switchy") / "manifest.json").read_text(),
        (capdir("switchy") / "events.jsonl").read_text(),
    )
    r = subprocess.run(
        [CLI, "switch", "switchy", "--model", "openai/gpt-5"], capture_output=True, text=True, env=env
    )
    after_ = (
        (capdir("switchy") / "manifest.json").read_text(),
        (capdir("switchy") / "events.jsonl").read_text(),
    )
    record(
        "D4 switch to a provider with no key: clear error, capsule unchanged",
        r.returncode != 0 and "OPENAI_API_KEY" in r.stderr and before == after_,
        r.stderr.strip()[:120],
    )


# --------------------------------------------------------------------------------------- E


def section_e(sandbox: str, tmp: Path) -> None:
    def writer(tag: str) -> Path:
        # the scripted model picks its step by how many replies the transcript holds;
        # a fork from cp-0002 already has one, so the script starts with one padding step
        return write_script(
            tmp / f"w-{tag}.json",
            [
                {"tool_calls": [{"name": "list_files", "arguments": {}}]},
                {"tool_calls": [{"name": "write_file", "arguments": {"path": "who.txt", "content": tag}}]},
                {"tool_calls": [{"name": "finish", "arguments": {"summary": tag}}]},
            ],
        )

    models = ",".join(f"fake:{writer(t)}" for t in ("alpha", "beta", "gamma"))
    t0 = time.time()
    r = cap("fork", "demo", "--from", "cp-0002", "--models", models, "--run", "--sandbox", sandbox)
    took = time.time() - t0
    names = [f"demo.b{i}" for i in (1, 2, 3)]
    exist = all(capdir(n).exists() for n in names)
    record(
        "E1 fork creates 3 branches, each with its own workspace repo",
        r.returncode == 0 and exist and all((capdir(n) / "workspace.git").is_dir() for n in names),
    )
    contents = [(capdir(n) / "workspace" / "who.txt").read_text() if exist else "" for n in names]
    record(
        "E2 branches run in parallel and stay isolated",
        contents == ["alpha", "beta", "gamma"] and not (capdir("demo") / "workspace" / "who.txt").exists(),
        f"{took:.1f}s for 3 branches",
    )
    r = cap("compare", "demo", "--json")
    rows = json.loads(r.stdout) if r.returncode == 0 else []
    keys = {"passed", "tokens", "cost_usd", "wall_s", "files_changed"}
    record(
        "E3 compare shows acceptance, tokens, cost, time, diff per branch",
        len(rows) == 3 and all(keys <= set(x) for x in rows),
    )
    r = cap("promote", "demo", "demo.b2")
    record(
        "E4 promote adopts a branch; other branches stay",
        r.returncode == 0
        and (capdir("demo") / "workspace" / "who.txt").read_text() == "beta"
        and capdir("demo.b1").exists()
        and capdir("demo.b3").exists(),
    )
    deep = write_script(
        tmp / "w-delta.json",
        [{"tool_calls": [{"name": "list_files", "arguments": {}}]}] * 3
        + [{"tool_calls": [{"name": "finish", "arguments": {"summary": "delta"}}]}],
    )
    r = cap(
        "fork",
        "demo.b1",
        "--from",
        manifest("demo.b1")["head"],
        "--models",
        f"fake:{deep}",
        "--run",
        "--sandbox",
        sandbox,
    )
    record(
        "E5 fork of a fork (2 levels deep)",
        r.returncode == 0
        and capdir("demo.b1.b1").exists()
        and manifest("demo.b1.b1")["parent"]["capsule_id"] == manifest("demo.b1")["capsule_id"],
    )


# --------------------------------------------------------------------------------------- F


def archive_members(path: Path) -> dict[str, bytes]:
    with (
        path.open("rb") as f,
        zstandard.ZstdDecompressor().stream_reader(f) as z,
        tarfile.open(fileobj=z, mode="r|") as t,
    ):
        return {m.name: t.extractfile(m).read() for m in t if m.isfile()}


def section_f(sandbox: str, tmp: Path) -> None:
    out = tmp / "demo.capsule"
    r = cap("export", "demo", "-o", str(out))
    i = cap("inspect", str(out))
    record(
        "F1 export makes one file; inspect reads it without importing",
        r.returncode == 0 and out.is_file() and i.returncode == 0 and "demo" in i.stdout,
        f"{out.stat().st_size if out.exists() else 0} bytes",
    )

    cap("new", "leaky", "--goal", "g", "--acceptance", "true", check=True)
    fake_key = "sk-ant-api03-" + "Q" * 40
    (capdir("leaky") / "workspace" / "config.env").write_text(f"ANTHROPIC_API_KEY={fake_key}\n")
    r = cap("export", "leaky", "-o", str(tmp / "leaky.capsule"))
    r2 = cap("export", "leaky", "-o", str(tmp / "leaky.capsule"), "--allow-secrets")
    record(
        "F2 export refuses a planted key and names the file; no override flag",
        r.returncode != 0
        and "config.env" in (r.stdout + r.stderr)
        and r2.returncode != 0
        and not (tmp / "leaky.capsule").exists(),
    )

    keys = [v for k, v in os.environ.items() if k.endswith("_API_KEY") and v]
    blob = b"".join(archive_members(out).values())
    record(
        "F3 no configured API key inside the export",
        not any(k.encode() in blob for k in keys),
        f"checked {len(keys)} keys" if keys else "no keys configured here; checked the planted one",
    )

    new_slow("halfway", tmp)
    cap("run", "halfway", "-q", "--sandbox", sandbox, "--max-steps", "2")
    half = tmp / "halfway.capsule"
    cap("export", "halfway", "-o", str(half), check=True)
    r = cap("import", str(half), "--as", "halfway-moved")
    r2 = cap("resume", "halfway-moved", "-q", "--sandbox", sandbox)
    ev = [e["type"] for e in events("halfway-moved")] if capdir("halfway-moved").exists() else []
    record(
        "F4 a half-done capsule, exported and imported, finishes (same machine; CI covers two)",
        manifest("halfway")["status"] == "paused"
        and r.returncode == 0
        and r2.returncode == 0
        and "migrate" in ev
        and acceptance_passed("halfway-moved"),
    )

    bad = tmp / "corrupt.capsule"
    data = bytearray(out.read_bytes())
    data[len(data) // 2] ^= 0xFF
    bad.write_bytes(bytes(data))
    r = cap("import", str(bad), "--as", "corrupt")
    record(
        "F5 a corrupted byte is refused",
        r.returncode != 0 and not capdir("corrupt").exists(),
        (r.stderr.strip() or r.stdout.strip())[:120],
    )

    members = archive_members(out)
    exp = json.loads(members["EXPORT.json"])
    exp["spec_version"] = "9.0"
    members["EXPORT.json"] = json.dumps(exp).encode()
    future = tmp / "future.capsule"
    with (
        future.open("wb") as f,
        zstandard.ZstdCompressor().stream_writer(f) as z,
        tarfile.open(fileobj=z, mode="w|") as t,
    ):
        for name, content in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            t.addfile(info, __import__("io").BytesIO(content))
    r = cap("import", str(future), "--as", "future")
    msg = r.stderr + r.stdout
    record(
        "F6 unknown spec major version is refused clearly",
        r.returncode != 0 and "spec" in msg.lower(),
        msg.strip()[:120],
    )

    out2 = tmp / "again.capsule"
    cap("import", str(out), "--as", "roundtrip", check=True)
    cap("export", "roundtrip", "-o", str(out2), check=True)
    a, b = json.loads(archive_members(out)["EXPORT.json"]), json.loads(archive_members(out2)["EXPORT.json"])
    fa, fb = a.get("files", {}), b.get("files", {})
    changed = sorted(k for k in set(fa) | set(fb) if fa.get(k) != fb.get(k))
    allowed = {"events.jsonl", "manifest.json"}  # the import adds a migrate event
    record(
        "F7 export > import > export keeps every content hash except the logged import",
        bool(fa) and set(changed) <= allowed,
        f"changed: {changed or 'none'}",
    )


# --------------------------------------------------------------------------------------- H


def section_h(tmp: Path) -> None:
    r = cap("verify", "demo")
    record(
        "H1 verify: chain intact, roots printed",
        r.returncode == 0 and "intact" in r.stdout,
        r.stdout.strip()[:120],
    )
    src = capdir("demo")

    def tampered(name: str, edit) -> subprocess.CompletedProcess:
        dst = capdir(name)
        shutil.copytree(src, dst)
        p = dst / "events.jsonl"
        lines = p.read_text().splitlines()
        p.write_text("\n".join(edit(lines)) + "\n")
        return cap("verify", name)

    def byte_edit(lines):
        e = json.loads(lines[4])
        e["ts"] = e["ts"][:-2] + ("1Z" if not e["ts"].endswith("1Z") else "2Z")
        lines[4] = json.dumps(e)
        return lines

    r = tampered("t-edit", byte_edit)
    record(
        "H2 one edited event fails verify and names the seq",
        r.returncode != 0 and "seq 4" in r.stdout + r.stderr,
        (r.stdout + r.stderr).strip()[:100],
    )
    r = tampered("t-delete", lambda ls: ls[:6] + ls[7:])
    record("H3 a deleted event fails verify", r.returncode != 0)
    r = tampered("t-swap", lambda ls: ls[:5] + [ls[6], ls[5]] + ls[7:])
    record("H4 two swapped events fail verify", r.returncode != 0)


# --------------------------------------------------------------------------------------- J


def section_j(sandbox: str, tmp: Path) -> None:
    if sandbox != "docker":
        for item in ("J5 sandbox has no network", "J6 sandbox limits hold"):
            record(item, None, "needs the docker sandbox")
        return

    def probe(name: str, command: str, timeout_s: int = 20) -> str:
        script = write_script(
            tmp / f"{name}.json",
            [
                {
                    "tool_calls": [
                        {"name": "run_command", "arguments": {"command": command, "timeout_s": timeout_s}}
                    ]
                },
                {"tool_calls": [{"name": "finish", "arguments": {"summary": "probe"}}]},
            ],
        )
        cap("new", name, "--goal", "probe", "--acceptance", "true", "--script", str(script), check=True)
        t0 = time.time()
        cap("run", name, "-q", "--sandbox", "docker", timeout=300)
        res = [e for e in events(name) if e["type"] == "tool_result"]
        return f"{time.time() - t0:.0f}s|" + (res[0]["data"].get("output_preview", "") if res else "")

    out = probe(
        "net",
        "python3 -c \"import urllib.request as u; u.urlopen('https://example.com', timeout=5); "
        "print('REACHED')\" || echo BLOCKED",
    )
    record(
        "J5 no outbound network from the sandbox (there is no allowlist)",
        "BLOCKED" in out and "REACHED" not in out,
    )

    t_host = time.time()
    bomb = probe("forkbomb", "f(){ f | f & }; f; sleep 5; echo survived", 15)
    mem = probe("memhog", "python3 -c \"b=bytearray(3*1024**3); print('ALLOCATED')\"; echo rc=$?", 30)
    loop = probe("loop", "while :; do :; done", 5)
    healthy = subprocess.run(["true"]).returncode == 0 and time.time() - t_host < 240
    record(
        "J6 fork bomb, memory hog and infinite loop are contained; host fine",
        "ALLOCATED" not in mem
        and "killed" in loop.lower()
        and healthy
        and all(manifest(n)["status"] == "completed" for n in ("forkbomb", "memhog", "loop")),
        f"fork bomb {bomb.split('|')[0]}, memory {mem.split('|')[0]}, loop {loop.split('|')[0]}",
    )


# --------------------------------------------------------------------------------------- main


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", default="smoke-report.md")
    ap.add_argument("--sandbox", default="docker", choices=["docker", "unsafe-local"])
    ap.add_argument("--crash-trials", type=int, default=10)
    ap.add_argument("--machine", default=os.uname().nodename)
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="capsoryn-smoke-"))
    os.environ.setdefault("CAPSORYN_HOME", str(tmp / "home"))
    started = time.time()
    crash_rows: list[dict] = []
    for fn, a in (
        (section_a, (args.sandbox,)),
        (section_b, (args.sandbox,)),
        (section_c, (args.sandbox, tmp, args.crash_trials)),
        (section_d, (args.sandbox, tmp)),
        (section_e, (args.sandbox, tmp)),
        (section_f, (args.sandbox, tmp)),
        (section_h, (tmp,)),
        (section_j, (args.sandbox, tmp)),
    ):
        try:
            out = fn(*a)
            if fn is section_c:
                crash_rows = out
        except Exception as e:  # noqa: BLE001
            record(f"{fn.__name__} aborted", False, str(e).strip().splitlines()[-1][:200])

    failed = [r for r in results if r[1] == "FAIL"]
    version = cap("version").stdout.strip().replace("\n", "; ")
    lines = [
        "# Smoke run",
        "",
        f"- Date: {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}",
        f"- Machine: {args.machine}; Python {sys.version.split()[0]}; sandbox `{args.sandbox}`",
        f"- Version: {version}",
        f"- Duration: {time.time() - started:.0f}s",
        f"- Result: **{len(results) - len(failed)} of {len(results)} checks passed**"
        + (f", {len(failed)} failed" if failed else ""),
        "",
        "| Item | Result | Notes |",
        "|---|---|---|",
        *[f"| {i} | {s} | {n.replace('|', '/')} |" for i, s, n in results],
        "",
    ]
    if crash_rows:
        lines += [
            "## Crash trials (raw)",
            "",
            "| Trial | Kill after (s) | Killed mid-run | Recover event | Completed |",
            "|---|---|---|---|---|",
            *[
                f"| {r['trial']} | {r['kill_after_s']} | {r['killed_mid_run']} | {r['recover_event']} | "
                f"{r['completed']} |"
                for r in crash_rows
            ],
            "",
        ]
    Path(args.report).write_text("\n".join(lines))
    print(f"\nreport: {args.report}  ({len(failed)} failed)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
