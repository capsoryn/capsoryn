#!/usr/bin/env python3
"""Model-switch bench: does a task still get done when it changes hands mid-way?

For each of the 10 tasks in tasks.py it runs three conditions:
  A      model A alone
  B      model B alone
  A>B    model A for --switch-after steps, then `capsoryn switch` to model B, then resume

Usage:
  python bench/switch_bench.py --model-a anthropic/claude-sonnet-5-5 --model-b openai/gpt-5
  python bench/switch_bench.py --model-a reference --model-b reference   # self-test, no keys

"reference" is a scripted model that writes each task's reference solution; it checks that
every task and its test are sound and that the harness works. Its numbers say nothing about
real models.

Writes results.jsonl (one line per run, raw) and summary.md into --out.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from tasks import TASKS  # noqa: E402

CLI = shutil.which("capsoryn") or "capsoryn"
TEST_FILE = "test_task.py"


def accept_command(test_body: str) -> str:
    """The expected test hash lives in the task definition, which the agent can't edit."""
    digest = hashlib.sha256(test_body.encode()).hexdigest()
    return (
        f"echo '{digest}  {TEST_FILE}' | sha256sum -c - >/dev/null && python -m unittest {TEST_FILE[:-3]} -v"
    )


def cap(*args: str, timeout: float = 1800) -> subprocess.CompletedProcess:
    return subprocess.run([CLI, *args], capture_output=True, text=True, timeout=timeout)


def reference_script(task: dict, path: Path) -> str:
    steps = [
        {
            "text": f"Writing {name}.",
            "tool_calls": [{"name": "write_file", "arguments": {"path": name, "content": body}}],
        }
        for name, body in task["solution"].items()
    ]
    steps.append(
        {
            "tool_calls": [
                {"name": "run_command", "arguments": {"command": f"python -m unittest {TEST_FILE[:-3]}"}}
            ]
        }
    )
    steps.append({"tool_calls": [{"name": "finish", "arguments": {"summary": "done"}}]})
    path.write_text(json.dumps(steps))
    return f"fake:{path}"


def model_id(spec: str, task: dict, work: Path, tag: str) -> str:
    return reference_script(task, work / f"ref-{task['id']}-{tag}.json") if spec == "reference" else spec


def prepare(task: dict, work: Path) -> tuple[Path, Path]:
    seed = work / f"seed-{task['id']}"
    shutil.rmtree(seed, ignore_errors=True)
    seed.mkdir(parents=True)
    for name, body in task.get("seed", {}).items():
        (seed / name).write_text(body)
    (seed / TEST_FILE).write_text(task["test"])
    spec = {
        "goal": f"{task['goal']} The tests in {TEST_FILE} describe what is expected; "
        f"don't change them. Run them with `python -m unittest {TEST_FILE[:-3]}`.",
        "acceptance": {"command": accept_command(task["test"]), "timeout_s": 120},
        "constraints": ["Standard library only."],
    }
    tj = work / f"task-{task['id']}.json"
    tj.write_text(json.dumps(spec))
    return seed, tj


def events(name: str) -> list[dict]:
    p = Path(os.environ["CAPSORYN_HOME"]) / "capsules" / name / "events.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines() if x]


def run_phase(name: str, budget: int, sandbox: str, retries: int) -> int:
    """Run up to `budget` model steps. If the provider fails (timeout, 429, 5xx), resume from the
    last checkpoint, at most `retries` times, within the same step budget. Returns resumes used."""
    start = len(events(name))
    for attempt in range(retries + 1):
        new = events(name)[start:]
        left = budget - sum(1 for e in new if e["type"] == "model_call")
        if left <= 0:
            return attempt - 1
        before = len(events(name))
        cap("resume" if attempt else "run", name, "-q", "--sandbox", sandbox, "--max-steps", str(left))
        if not stopped_by_provider(events(name)[before:]) or attempt == retries:
            return attempt
        time.sleep(min(60, 10 * 2**attempt))
    return retries


def stopped_by_provider(ev: list[dict]) -> bool:
    return any(e["type"] == "error" and e["data"].get("where") == "model" for e in ev)


def one_run(
    task: dict,
    cond: str,
    a: str,
    b: str,
    switch_after: int,
    max_steps: int,
    sandbox: str,
    work: Path,
    run_tag: str,
    retries: int,
) -> dict:
    name = f"sw-{run_tag}-{task['id']}-{cond.replace('>', 'to').lower()}"
    seed, tj = prepare(task, work)
    first = model_id(a if cond in ("A", "A>B") else b, task, work, "a" if cond != "B" else "b")
    t0 = time.time()
    err = ""
    r = cap("new", name, "--task", str(tj), "--seed", str(seed), "--model", first)
    if r.returncode:
        return {"task": task["id"], "condition": cond, "error": r.stderr.strip()[-300:]}
    if cond == "A>B":
        resumes = run_phase(name, switch_after, sandbox, retries)
        second = model_id(b, task, work, "b")
        r = cap("switch", name, "--model", second)
        if r.returncode:
            err = r.stderr.strip()[-300:]
        else:
            resumes += run_phase(name, max_steps - switch_after, sandbox, retries)
    else:
        resumes = run_phase(name, max_steps, sandbox, retries)
    ev = events(name)
    calls = [e["data"] for e in ev if e["type"] == "model_call"]
    acc = [e["data"] for e in ev if e["type"] == "acceptance"]
    switch_seq = next((e["seq"] for e in ev if e["type"] == "model_switch"), None)
    return {
        "task": task["id"],
        "condition": cond,
        "model_a": a,
        "model_b": b,
        "passed": bool(acc) and acc[-1]["passed"],
        "finished": bool(acc),
        "steps": len(calls),
        "steps_after_switch": sum(
            1 for e in ev if e["type"] == "model_call" and switch_seq is not None and e["seq"] > switch_seq
        ),
        "input_tokens": sum(c["input_tokens"] for c in calls),
        "output_tokens": sum(c["output_tokens"] for c in calls),
        "cost_usd": round(sum(c["cost_usd"] for c in calls), 6),
        "compactions": sum(1 for e in ev if e["type"] == "compact"),
        "wall_s": round(time.time() - t0, 1),
        "provider_resumes": resumes,
        "ended_on_provider_error": stopped_by_provider(
            ev[max((i for i, e in enumerate(ev) if e["type"] == "run_started"), default=0) :]
        ),
        "error": err or next((e["data"]["message"][:300] for e in ev if e["type"] == "error"), ""),
        "capsule": name,
    }


def cost_cell(rs: list[dict], args: argparse.Namespace) -> str:
    total = sum(r.get("cost_usd", 0) for r in rs)
    if total == 0 and "reference" not in (args.model_a, args.model_b):
        return "not priced"  # LiteLLM has no price for the model (e.g. GigaChat): $0 would mislead
    return f"${total:.4f}"


def summary(rows: list[dict], args: argparse.Namespace) -> str:
    lines = [
        "# Model-switch bench",
        "",
        f"- Date: {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}",
        f"- Model A: `{args.model_a}`; model B: `{args.model_b}`; switch after {args.switch_after} steps; "
        f"sandbox `{args.sandbox}`; at most {args.max_steps} steps per task",
        "",
    ]
    if args.model_a == "reference" or args.model_b == "reference":
        lines += [
            "This run uses the scripted reference model: it checks that the tasks, their tests and the "
            "harness work. It says nothing about how real models do.",
            "",
        ]
    lines += ["| Condition | Passed | Steps (median) | Tokens | Cost |", "|---|---|---|---|---|"]
    for cond in ("A", "B", "A>B"):
        rs = [r for r in rows if r.get("condition") == cond]
        if not rs:
            continue
        steps = sorted(r.get("steps", 0) for r in rs)
        lines.append(
            f"| {cond} | {sum(r.get('passed', False) for r in rs)}/{len(rs)} | {steps[len(steps) // 2]} | "
            f"{sum(r.get('input_tokens', 0) + r.get('output_tokens', 0) for r in rs):,} | "
            f"{cost_cell(rs, args)} |"
        )
    lines += ["", "| Task | A | B | A>B |", "|---|---|---|---|"]
    for t in dict.fromkeys(r["task"] for r in rows):
        cells = []
        for cond in ("A", "B", "A>B"):
            r = next((x for x in rows if x["task"] == t and x.get("condition") == cond), None)
            cells.append(
                "-" if r is None else ("pass" if r.get("passed") else "fail") + f" ({r.get('steps', 0)})"
            )
        lines.append(f"| {t} | " + " | ".join(cells) + " |")
    resumed = sum(r.get("provider_resumes", 0) for r in rows)
    ended = sum(bool(r.get("ended_on_provider_error")) for r in rows)
    lines += [
        "",
        f"Provider errors (timeouts, 429s, 5xx): {resumed} resumes from a checkpoint (at most "
        f"{args.provider_retries} per phase, same step budget); {ended} runs still ended on a provider "
        "error and count as failed.",
    ]
    lines += ["", "Numbers in brackets are model steps. Raw data: `results.jsonl`."]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-a", required=True)
    ap.add_argument("--model-b", required=True)
    ap.add_argument("--switch-after", type=int, default=2)
    ap.add_argument("--max-steps", type=int, default=20)
    ap.add_argument("--sandbox", default="docker", choices=["docker", "e2b", "unsafe-local"])
    ap.add_argument("--tasks", default="all", help="comma-separated task ids")
    ap.add_argument("--conditions", default="A,B,A>B")
    ap.add_argument("--provider-retries", type=int, default=3, help="resumes after a provider error")
    ap.add_argument("--out", default="bench-results/switch")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="capsoryn-bench-"))
    os.environ.setdefault("CAPSORYN_HOME", str(work / "home"))
    wanted = None if args.tasks == "all" else set(args.tasks.split(","))
    run_tag = time.strftime("%H%M%S")
    rows = []
    with (out / "results.jsonl").open("w") as f:
        for task in TASKS:
            if wanted and task["id"] not in wanted:
                continue
            for cond in args.conditions.split(","):
                row = one_run(
                    task,
                    cond,
                    args.model_a,
                    args.model_b,
                    args.switch_after,
                    args.max_steps,
                    args.sandbox,
                    work,
                    run_tag,
                    args.provider_retries,
                )
                rows.append(row)
                f.write(json.dumps(row) + "\n")
                f.flush()
                print(
                    f"{task['id']:<12} {cond:<4} {'pass' if row.get('passed') else 'FAIL'} "
                    f"steps={row.get('steps')} {row.get('error', '')[:80]}",
                    flush=True,
                )
    (out / "summary.md").write_text(summary(rows, args))
    print(f"\n{out / 'summary.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
