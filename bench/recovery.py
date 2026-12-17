#!/usr/bin/env python3
"""Recovery bench: kill -9 a run at a random moment, resume, and check the result.

Each trial creates a capsule with a scripted model (no API keys, no cost), starts a run,
kills the whole process group with SIGKILL after a random delay, then resumes. A trial
succeeds when the resumed run completes, its acceptance command passes and the log verifies.

Usage: python bench/recovery.py --trials 100 --sandbox docker --out bench-results/recovery
Writes trials.csv (raw, one row per trial) and summary.md.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CLI = shutil.which("capsoryn") or "capsoryn"

# Mixed step types: file writes (fast), commands of different lengths, a git-heavy step.
STEPS = [
    {"tool_calls": [{"name": "write_file", "arguments": {"path": "a.txt", "content": "a\n"}}]},
    {"tool_calls": [{"name": "run_command", "arguments": {"command": "sleep 0.3; echo b > b.txt"}}]},
    {
        "tool_calls": [
            {
                "name": "run_command",
                "arguments": {
                    "command": "mkdir -p many && for i in $(seq 1 200); do echo $i > many/f$i.txt; done"
                },
            }
        ]
    },
    {"tool_calls": [{"name": "write_file", "arguments": {"path": "c.txt", "content": "c\n"}}]},
    {"tool_calls": [{"name": "run_command", "arguments": {"command": "sleep 0.6; echo d > d.txt"}}]},
    {"tool_calls": [{"name": "finish", "arguments": {"summary": "done"}}]},
]
ACCEPT = "test \"$(cat a.txt b.txt c.txt d.txt | tr -d '\\n')\" = abcd && test $(ls many | wc -l) = 200"


def cap(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([CLI, *args], capture_output=True, text=True, timeout=600)


def events(name: str) -> list[dict]:
    p = Path(os.environ["CAPSORYN_HOME"]) / "capsules" / name / "events.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines() if x]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=100)
    ap.add_argument("--sandbox", default="docker", choices=["docker", "unsafe-local"])
    ap.add_argument("--seed", type=int, default=4663)
    ap.add_argument("--out", default="bench-results/recovery")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="capsoryn-recovery-"))
    os.environ.setdefault("CAPSORYN_HOME", str(work / "home"))
    script = work / "script.json"
    script.write_text(json.dumps(STEPS))
    rng = random.Random(args.seed)

    # Measure one uninterrupted run to pick kill times across its whole length.
    cap("new", "baseline", "--goal", "bench", "--acceptance", ACCEPT, "--script", str(script))
    t0 = time.time()
    cap("run", "baseline", "-q", "--sandbox", args.sandbox)
    full = time.time() - t0

    rows = []
    for i in range(args.trials):
        name = f"r{i:03d}"
        cap("new", name, "--goal", "bench", "--acceptance", ACCEPT, "--script", str(script))
        delay = rng.uniform(0.05, full)
        p = subprocess.Popen(
            [CLI, "run", name, "-q", "--sandbox", args.sandbox],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(delay)
        killed = p.poll() is None
        if killed:
            os.killpg(p.pid, signal.SIGKILL)
        p.wait()
        before = events(name)
        last_type = before[-1]["type"] if before else ""
        t1 = time.time()
        r = cap("resume", name, "-q", "--sandbox", args.sandbox)
        resume_s = time.time() - t1
        ev = events(name)
        rec = [e["data"] for e in ev if e["type"] == "recover"]
        acc = [e["data"] for e in ev if e["type"] == "acceptance"]
        # Success is the end state, not resume's exit code: a run that finished before its kill
        # time is (correctly) refused by resume as already completed.
        status = json.loads(
            (Path(os.environ["CAPSORYN_HOME"]) / "capsules" / name / "manifest.json").read_text()
        )["status"]
        ok = status == "completed" and bool(acc) and acc[-1]["passed"] and cap("verify", name).returncode == 0
        ok &= sum(1 for e in ev if e["type"] == "acceptance" and e["data"]["passed"]) == 1  # finished once
        rows.append(
            {
                "trial": i,
                "kill_after_s": round(delay, 3),
                "killed_mid_run": killed,
                "last_event_before_kill": last_type,
                "recovered_from": rec[0]["to_checkpoint"] if rec else "",
                "dropped_messages": rec[0]["dropped_messages"] if rec else 0,
                "workspace_was_dirty": rec[0]["workspace_dirty"] if rec else False,
                "resume_exit": r.returncode,
                "resume_s": round(resume_s, 2),
                "completed_and_verified": ok,
            }
        )
        print(f"{name} kill@{delay:5.2f}s killed={killed!s:<5} last={last_type:<12} ok={ok}", flush=True)

    with (out / "trials.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    killed = [r for r in rows if r["killed_mid_run"]]
    good_killed = sum(r["completed_and_verified"] for r in killed)
    by_phase: dict[str, list[int]] = {}
    for r in killed:
        by_phase.setdefault(r["last_event_before_kill"] or "(none)", [0, 0])
        by_phase[r["last_event_before_kill"] or "(none)"][0] += 1
        by_phase[r["last_event_before_kill"] or "(none)"][1] += r["completed_and_verified"]
    md = [
        "# Recovery bench",
        "",
        f"- Date: {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}",
        f"- Sandbox `{args.sandbox}`; {args.trials} trials; random seed {args.seed}; "
        f"an uninterrupted run takes {full:.1f}s; kill times drawn uniformly across it",
        f"- Python {sys.version.split()[0]}; capsoryn {cap('version').stdout.split()[1]}",
        "",
        f"**{good_killed}/{len(killed)} runs killed mid-run were recovered, completed and verified.** "
        f"({len(rows) - len(killed)} runs finished before their kill time; "
        f"{sum(r['completed_and_verified'] for r in rows)}/{len(rows)} trials ended verified overall.)",
        "",
        "| Last event before the kill | Kills | Recovered |",
        "|---|---|---|",
        *[f"| {k} | {v[0]} | {v[1]} |" for k, v in sorted(by_phase.items(), key=lambda x: -x[1][0])],
        "",
        f"Median resume time: {sorted(r['resume_s'] for r in rows)[len(rows) // 2]:.1f}s. "
        "Raw data: `trials.csv`.",
    ]
    (out / "summary.md").write_text("\n".join(md) + "\n")
    print(f"\n{out / 'summary.md'}")
    return 0 if good_killed == len(killed) else 1


if __name__ == "__main__":
    sys.exit(main())
