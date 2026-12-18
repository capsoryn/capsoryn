"""The agent loop: ask the model, run its tool calls, record everything, repeat."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import dataclass

from . import checkpoint
from .canonical import sha256_hex
from .capsule import Capsule, CapsuleError, _migrate_legacy, git_dir, secure_git_dir
from .context import build_view
from .gateway import ModelError, get_model
from .redact import redact
from .sandbox import SandboxLost, WorkspaceFull, cleanup_orphans, make_sandbox
from .tools import TOOLS, command_timeout, execute

DEFAULT_MAX_STEPS = 30
PAUSE_FILE = ".pause"
PREVIEW = 400

SYSTEM_PROMPT = """You are an autonomous software agent working inside a sandboxed workspace (/workspace, no \
network). Use the tools to complete the task. Work in small steps, check your work by running \
commands, and call `finish` with a short summary when the task is complete.

Files: a file exists only after you save it with the `write_file` tool. Code shown in a message is \
not saved, so save every file before you run anything. Commands already start in /workspace. Give \
file tools paths relative to it, such as `main.py`. Unless the task says otherwise, keep files at \
the top level.

Python tests: put unittest tests in their own file named `test_<module>.py`, next to the module, \
so `python -m unittest` finds them. "Ran 0 tests" means the tests were not found, not that they \
passed.

When a check fails, read the error and decide which side is wrong before changing anything. \
Don't write the same file again unchanged. Fix the code if the code is wrong. Change a test only \
if its expected value is wrong by the task's own rules, never just to make it pass.

If the task gives a success check, run that exact command and see it pass before you call \
`finish`."""


@dataclass
class RunResult:
    status: str  # completed | failed | budget_exceeded | interrupted | paused
    reason: str
    steps: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    acceptance_passed: bool | None


def task_prompt(task: dict) -> str:
    parts = [f"Task:\n{task['goal']}"]
    if task.get("constraints"):
        parts.append("Constraints:\n" + "\n".join(f"- {c}" for c in task["constraints"]))
    if task.get("acceptance"):
        parts.append(f"Success check (must exit 0): `{task['acceptance']['command']}`")
    return "\n\n".join(parts)


# How a run's end status maps to the capsule's status.
MANIFEST_STATUS = {"completed": "completed", "budget_exceeded": "paused", "sandbox_lost": "paused",
                   "interrupted": "paused", "paused": "paused"}


def run(
    cap: Capsule,
    sandbox_kind: str = "docker",
    max_steps: int | None = None,
    on_event: Callable[[dict], None] | None = None,
) -> RunResult:
    emit = on_event or (lambda ev: None)

    def emit_cp(record: dict) -> None:
        emit(cap.events.read()[-1])

    def log(type_: str, data: dict) -> dict:
        ev = cap.events.append(type_, data)
        emit(ev)
        return ev

    with cap.lock():
        # The repository never enters the sandbox; re-assert its safe config on every run anyway.
        _migrate_legacy(cap.workspace)
        secure_git_dir(git_dir(cap.workspace))
        m = cap.manifest
        if sandbox_kind == "docker":
            cleanup_orphans(m["capsule_id"])
        rec = checkpoint.recover_if_needed(cap)
        if rec.needed:
            emit(cap.events.read()[-1])
        m = cap.manifest
        # A run killed after logging run_ended but before updating the manifest: the log
        # says how it ended, so don't run the finished task again.
        runs = [e for e in cap.events.read() if e["type"] in ("run_started", "run_ended")]
        last = runs[-1] if runs else None
        if m["status"] == "running" and last is not None and last["type"] == "run_ended":
            cap.update_manifest(status=MANIFEST_STATUS.get(last["data"]["status"], "failed"))
            m = cap.manifest
        if m["status"] in ("completed",):
            raise CapsuleError(f"capsule {m['name']!r} is already {m['status']}")
        task = cap.task
        budget = task.get("budget", {})
        limit_steps = max_steps or budget.get("max_steps") or DEFAULT_MAX_STEPS
        model = get_model(m["model"], base_dir=cap.root)
        sandbox = make_sandbox(sandbox_kind, cap.workspace, m)

        if not cap.transcript():
            cap.add_message({"role": "system", "content": [{"type": "text", "text": SYSTEM_PROMPT}]})
            cap.add_message({"role": "user", "content": [{"type": "text", "text": task_prompt(task)}]})
        if not cap.manifest["head"]:
            emit_cp(checkpoint.create(cap, m["model"]))

        cap.update_manifest(status="running")
        log("run_started", {"model": model.name, "sandbox": sandbox_kind})
        t0 = time.monotonic()
        steps = in_tok = out_tok = 0
        cost = 0.0
        # Token/cost budgets are per capsule: start from what earlier runs already used.
        base = checkpoint.load(cap, cap.manifest["head"])["usage"]
        pause_flag = cap.root / PAUSE_FILE
        # Set by a hosted server: the user's remaining credit for this run.
        env_cap = os.environ.get("CAPSORYN_RUN_MAX_USD")
        run_max_usd = float(env_cap) if env_cap else None
        pause_flag.unlink(missing_ok=True)

        def usage() -> dict:
            return {"input_tokens": base["input_tokens"] + in_tok,
                    "output_tokens": base["output_tokens"] + out_tok,
                    "cost_usd": round(base["cost_usd"] + cost, 6)}

        status, reason, finished = "failed", "", False
        interrupted: BaseException | None = None
        passed = None
        last_compacted = 0
        try:
            sandbox.start()
            while not finished:
                if pause_flag.exists():
                    pause_flag.unlink(missing_ok=True)
                    status, reason = "paused", "pause requested"
                    break
                if steps >= limit_steps:
                    status, reason = "budget_exceeded", f"max_steps {limit_steps} reached"
                    break
                u = usage()
                used = u["input_tokens"] + u["output_tokens"]
                if budget.get("max_tokens") and used >= budget["max_tokens"]:
                    status, reason = "budget_exceeded", f"max_tokens {budget['max_tokens']} reached"
                    break
                if budget.get("max_usd") is not None and u["cost_usd"] >= budget["max_usd"] > 0:
                    status, reason = "budget_exceeded", f"max_usd {budget['max_usd']} reached"
                    break
                if run_max_usd is not None and cost >= run_max_usd:
                    status, reason = "budget_exceeded", f"run credit limit ${run_max_usd} reached"
                    break
                if budget.get("max_wall_s") and time.monotonic() - t0 >= budget["max_wall_s"]:
                    status, reason = "budget_exceeded", f"max_wall_s {budget['max_wall_s']} reached"
                    break

                view = build_view(cap.transcript(), model.max_input_tokens)
                if view.compacted != last_compacted:
                    summary_path = cap.root / "state" / "summary.md"
                    if view.summary is not None:
                        summary_path.write_text(view.summary + "\n", encoding="utf-8")
                    log("compact", {"compacted_messages": view.compacted,
                                    "max_input_tokens": model.max_input_tokens})
                    last_compacted = view.compacted
                try:
                    turn = model.complete(view.messages, TOOLS)
                except ModelError as e:
                    log("error", {"where": "model", "message": redact(str(e))[:2000]})
                    status, reason = "failed", f"model error: {redact(str(e))}"
                    break
                steps += 1
                in_tok += turn.input_tokens
                out_tok += turn.output_tokens
                cost += turn.cost_usd
                log("model_call", {
                    "model": turn.model, "input_tokens": turn.input_tokens,
                    "output_tokens": turn.output_tokens, "cost_usd": turn.cost_usd,
                    "latency_ms": turn.latency_ms, "finish": turn.finish,
                })  # fmt: skip

                msg: dict = {"role": "assistant", "content": [], "model": turn.model}
                if turn.text:
                    msg["content"] = [{"type": "text", "text": turn.text}]
                if turn.tool_calls:
                    msg["tool_calls"] = [
                        {"id": c.id, "name": c.name, "arguments": c.arguments}
                        for c in turn.tool_calls
                    ]
                cap.add_message(msg)

                if not turn.tool_calls:
                    # Model replied without acting; nudge it so the loop can't stall silently.
                    cap.add_message({"role": "user", "content": [{"type": "text", "text":
                        "Continue with the tools. Code in a message is not saved; use `write_file`. "
                        "Call `finish` if the task is complete."}]})

                for c in turn.tool_calls:
                    log("tool_call", {"id": c.id, "name": c.name, "arguments": c.arguments})
                    t_tool = time.monotonic()
                    res = execute(c.name, c.arguments, cap.workspace, sandbox)
                    tool_ms = int((time.monotonic() - t_tool) * 1000)
                    log("tool_result", {
                        "id": c.id, "ok": res.ok, "duration_ms": tool_ms,
                        "output_sha256": sha256_hex(res.output),
                        "output_preview": res.output[:PREVIEW],
                    })  # fmt: skip
                    cap.add_message({
                        "role": "tool", "tool_call_id": c.id,
                        "content": [{"type": "text", "text": res.output}],
                    })  # fmt: skip
                    if res.finished:
                        finished = True
                        reason = res.output
                if getattr(sandbox, "full", False):
                    sandbox.check_size()
                # One checkpoint per step: a crash loses at most the step in progress.
                emit_cp(checkpoint.create(cap, turn.model, usage()))

            if finished:
                acc = task.get("acceptance")
                if acc:
                    t_acc = time.monotonic()
                    r = sandbox.exec(acc["command"], command_timeout(acc.get("timeout_s", 300)))
                    acc_ms = int((time.monotonic() - t_acc) * 1000)
                    passed = r.exit_code == 0
                    log("acceptance", {
                        "command": acc["command"], "exit_code": r.exit_code, "passed": passed,
                        "duration_ms": acc_ms,
                        "output_preview": r.output[-PREVIEW:],
                    })  # fmt: skip
                    status = "completed" if passed else "failed"
                    if not passed:
                        reason = f"acceptance check failed (exit {r.exit_code})"
                else:
                    status = "completed"
        except KeyboardInterrupt as e:
            status, reason, interrupted = "interrupted", "stopped by user", e
        except WorkspaceFull as e:
            log("error", {"where": "sandbox", "message": str(e)})
            status, reason = "failed", f"{e}. The last step was undone."
            sandbox.stop()
            checkpoint.discard_step(cap)
        except SandboxLost as e:
            # Nothing from the step in progress is checkpointed; the next run's recovery
            # rolls it back and the step runs again in a fresh sandbox.
            log("error", {"where": "sandbox", "message": redact(str(e))[:2000]})
            status, reason = "sandbox_lost", f"{e}. Resume to redo the last step in a new sandbox."
        except Exception as e:
            msg = redact(f"{type(e).__name__}: {e}")
            log("error", {"where": "runtime", "message": msg[:2000]})
            status, reason, interrupted = "failed", msg, e
        finally:
            sandbox.stop()

        manifest_status = MANIFEST_STATUS.get(status, "failed")
        log("run_ended", {"status": status, "reason": reason[:500], "steps": steps})
        cap.update_manifest(status=manifest_status)
        if interrupted is not None and not isinstance(interrupted, KeyboardInterrupt):
            raise interrupted
        return RunResult(status, reason, steps, in_tok, out_tok, cost, passed)
