"""`capsoryn` command line."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Annotated

import typer

from . import SPEC_VERSION, __version__, checkpoint, ops, portable
from .agent import PAUSE_FILE
from .agent import run as run_agent
from .capsule import DEFAULT_IMAGE, Capsule, CapsuleError, capsules_dir, home
from .events import merkle_root
from .gateway import ModelError
from .sandbox import DockerSandbox, SandboxError

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Portable AI agent runtime.")

ENV_KEYS = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "gigachat": "GIGACHAT_CREDENTIALS",
    "e2b sandbox": "E2B_API_KEY",
}


def fail(msg: str, code: int = 1) -> None:
    typer.secho(f"error: {msg}", fg="red", err=True)
    raise typer.Exit(code)


def open_capsule(name: str) -> Capsule:
    try:
        return Capsule.open(name)
    except CapsuleError as e:
        fail(str(e))
        raise  # unreachable


@app.command()
def version() -> None:
    """Print runtime and spec versions."""
    typer.echo(f"capsoryn {__version__} (capsule spec {SPEC_VERSION})")


@app.command()
def doctor() -> None:
    """Check the local environment."""
    ok = True
    d_ok, d_msg = DockerSandbox.available()
    typer.echo(f"[{'ok' if d_ok else 'FAIL'}] sandbox: {d_msg}")
    ok &= d_ok
    typer.echo(f"[{'ok' if shutil.which('git') else 'FAIL'}] git")
    ok &= bool(shutil.which("git"))
    h = home()
    try:
        capsules_dir().mkdir(parents=True, exist_ok=True)
        writable = os.access(capsules_dir(), os.W_OK)
    except OSError:
        writable = False
    typer.echo(f"[{'ok' if writable else 'FAIL'}] data dir: {h}")
    ok &= writable
    for prov, var in ENV_KEYS.items():
        state = "set" if os.environ.get(var) else "not set (only needed for that provider)"
        typer.echo(f"[{'ok' if os.environ.get(var) else 'warn'}] {prov} key ({var}): {state}")
    if not ok:
        raise typer.Exit(1)


@app.command()
def new(
    name: str,
    goal: Annotated[str | None, typer.Option(help="Task goal (or use --task).")] = None,
    task: Annotated[Path | None, typer.Option(help="Path to a task.json.")] = None,
    model: Annotated[str, typer.Option(help="Model id, e.g. anthropic/claude-sonnet-5-5.")] = "fake",
    acceptance: Annotated[str | None, typer.Option(help="Success command (exit 0).")] = None,
    seed: Annotated[Path | None, typer.Option(help="Directory to copy into the workspace.")] = None,
    script: Annotated[
        Path | None, typer.Option(help="Fake-model script; copied into the capsule.")
    ] = None,
    image: Annotated[str, typer.Option(help="Sandbox image.")] = DEFAULT_IMAGE,
) -> None:
    """Create a capsule."""
    if bool(goal) == bool(task):
        fail("give exactly one of --goal or --task")
    if task:
        try:
            t = json.loads(task.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            fail(f"cannot read task file: {e}")
    else:
        t = {"goal": goal}
    if acceptance:
        t["acceptance"] = {"command": acceptance, "timeout_s": 300}
    if seed and not seed.is_dir():
        fail(f"seed {seed} is not a directory")
    if script:
        if not model.startswith("fake"):
            fail("--script only applies to the fake model")
        model = "fake:fake-script.json"
    try:
        cap = Capsule.create(name, t, model, image=image, seed=seed)
    except CapsuleError as e:
        fail(str(e))
    if script:
        shutil.copyfile(script, cap.root / "fake-script.json")
    typer.echo(f"created {name} ({cap.manifest['capsule_id']}) at {cap.root}")


@app.command("run")
@app.command("resume", help="Continue a paused, failed or crashed capsule (same as run).")
def run_cmd(
    name: str,
    sandbox: Annotated[str, typer.Option(help="docker | e2b | unsafe-local")] = "docker",
    max_steps: Annotated[int | None, typer.Option(help="Override the step budget.")] = None,
    quiet: Annotated[bool, typer.Option("--quiet", "-q")] = False,
) -> None:
    """Run (or continue) a capsule's agent."""
    cap = open_capsule(name)
    if sandbox == "unsafe-local":
        typer.secho("warning: unsafe-local runs commands directly on this machine",
                    fg="yellow", err=True)

    def show(ev: dict) -> None:
        if quiet:
            return
        d, t = ev["data"], ev["type"]
        if t == "model_call":
            line = f"{d['model']}  in={d['input_tokens']} out={d['output_tokens']}"
        elif t == "tool_call":
            arg = json.dumps(d["arguments"], ensure_ascii=False)
            line = f"{d['name']} {arg[:100]}{'…' if len(arg) > 100 else ''}"
        elif t == "tool_result":
            line = ("ok " if d["ok"] else "ERR ") + d["output_preview"].splitlines()[0][:100] \
                if d["output_preview"] else ("ok" if d["ok"] else "ERR")
        elif t == "checkpoint":
            line = f"{d['id']}  workspace {d['workspace_commit'][:10]}"
        elif t in ("recover", "restore"):
            line = f"back to {d['to_checkpoint']} (dropped {d['dropped_messages']} messages)"
        elif t == "acceptance":
            line = f"{d['command']} -> exit {d['exit_code']} ({'PASS' if d['passed'] else 'FAIL'})"
        else:
            line = json.dumps(d, ensure_ascii=False)[:120]
        typer.echo(f"#{ev['seq']:<4} {t:<12} {line}")

    try:
        r = run_agent(cap, sandbox_kind=sandbox, max_steps=max_steps, on_event=show)
    except (CapsuleError, SandboxError, ModelError) as e:
        fail(str(e))
    color = "green" if r.status == "completed" else "yellow" if r.status != "failed" else "red"
    typer.secho(
        f"{r.status}: {r.reason.strip()[:200]} | steps={r.steps} tokens={r.input_tokens}"
        f"+{r.output_tokens} cost=${r.cost_usd:.4f}",
        fg=color,
    )
    if r.status == "failed":
        raise typer.Exit(2)


@app.command("ls")
def ls() -> None:
    """List capsules."""
    caps = Capsule.list_all()
    if not caps:
        typer.echo(f"no capsules in {capsules_dir()}")
        return
    for c in caps:
        m = c.manifest
        typer.echo(f"{m['name']:<24} {m['status']:<10} {m['model']:<32} {m['updated_at'][:19]}")


@app.command()
def show(name: str, events: Annotated[int, typer.Option(help="Last N events.")] = 10) -> None:
    """Show a capsule's manifest and recent events."""
    cap = open_capsule(name)
    typer.echo(json.dumps(cap.manifest, indent=2))
    for ev in cap.events.read()[-events:]:
        typer.echo(f"#{ev['seq']:<4} {ev['ts'][:19]} {ev['type']:<12} "
                   f"{json.dumps(ev['data'], ensure_ascii=False)[:100]}")


@app.command()
def validate(name: str) -> None:
    """Validate a capsule against the Agent Capsule spec."""
    problems = open_capsule(name).validate()
    if problems:
        for p in problems:
            typer.secho(p, fg="red")
        raise typer.Exit(1)
    typer.secho(f"valid (spec {SPEC_VERSION})", fg="green")


@app.command()
def verify(
    name: str,
    onchain: Annotated[bool, typer.Option("--onchain", help="Also check anchors on-chain.")] = False,
) -> None:
    """Check the event hash chain and every checkpoint's root (and anchors with --onchain)."""
    from . import anchor as anc

    cap = open_capsule(name)
    problems = anc.verify_local(cap)
    if problems:
        for p in problems:
            typer.secho(f"BROKEN: {p}", fg="red")
        raise typer.Exit(1)
    events = cap.events.read()
    root = merkle_root([e["hash"] for e in events])
    typer.secho(f"intact: {len(events)} events, {len(checkpoint.committed_ids(cap))} checkpoint "
                f"roots match, root {root}", fg="green")
    if onchain:
        checks = anc.verify_onchain(cap)
        if not checks:
            typer.echo("no anchors yet (capsoryn anchor NAME --network ...)")
        for c in checks:
            typer.secho(f"{'OK ' if c.ok else 'BAD'} {c.checkpoint}: {c.reason}  {c.explorer or c.tx_hash}",
                        fg="green" if c.ok else "red")
        if any(not c.ok for c in checks):
            raise typer.Exit(1)


@app.command("anchor")
def anchor_cmd(
    name: str,
    network: Annotated[str, typer.Option(help="rh-testnet | rh-mainnet | local")] = "rh-testnet",
    checkpoint_id: Annotated[str | None, typer.Option("--checkpoint", help="Default: head.")] = None,
    keystore: Annotated[str | None, typer.Option(help="Foundry keystore name or path.")] = None,
) -> None:
    """Publish a checkpoint's event root on-chain (ReceiptRegistry)."""
    from . import anchor as anc

    cap = open_capsule(name)
    try:
        acct = anc.load_account(keystore)
        e = anc.anchor(cap, checkpoint_id, network, acct)
    except CapsuleError as err:
        fail(str(err))
    net = anc.NETWORKS[network]
    link = f"{net['explorer']}/tx/{e['tx_hash']}" if net.get("explorer") else e["tx_hash"]
    typer.secho(f"anchored {name} {e['checkpoint']} root {e['event_root'][:16]}… in block "
                f"{e['block']}: {link}", fg="green")


@app.command()
def checkpoints(name: str) -> None:
    """List a capsule's checkpoints (* = head)."""
    cap = open_capsule(name)
    head = cap.manifest["head"]
    cps = checkpoint.list_all(cap)
    if not cps:
        typer.echo("no checkpoints yet")
        return
    for cp in cps:
        u = cp["usage"]
        mark = "*" if cp["id"] == head else " "
        typer.echo(
            f"{mark} {cp['id']}  {cp['created_at'][:19]}  {cp['model']:<28} "
            f"msgs={cp['transcript_len']:<4} tokens={u['input_tokens'] + u['output_tokens']:<7} "
            f"${u['cost_usd']:.4f}  {cp['workspace_commit'][:10]}  parent={cp['parent']}"
        )


@app.command()
def restore(name: str, checkpoint_id: str) -> None:
    """Move a capsule back to a checkpoint (later checkpoints stay in history)."""
    cap = open_capsule(name)
    try:
        with cap.lock():
            checkpoint.restore(cap, checkpoint_id)
    except CapsuleError as e:
        fail(str(e))
    typer.secho(f"restored {name} to {checkpoint_id}; status paused. Continue with: "
                f"capsoryn resume {name}", fg="green")


@app.command()
def pause(name: str) -> None:
    """Ask a running capsule to stop after its current step."""
    cap = open_capsule(name)
    if not cap.is_locked():
        fail(f"{name} is not running (status: {cap.manifest['status']})")
    (cap.root / PAUSE_FILE).touch()
    typer.echo(f"pause requested; {name} will stop after the current step")


@app.command()
def switch(
    name: str,
    model: Annotated[str, typer.Option(help="New model id (or fake:path/to/script.json).")],
) -> None:
    """Hand the task to a different model. The next run continues with it."""
    cap = open_capsule(name)
    old = cap.manifest["model"]
    try:
        new = ops.switch(cap, model)
    except CapsuleError as e:
        fail(str(e))
    typer.secho(f"{name}: {old} -> {new}. Continue with: capsoryn resume {name}", fg="green")


@app.command()
def fork(
    name: str,
    checkpoint_id: Annotated[str, typer.Option("--from", help="Checkpoint to fork from.")],
    models: Annotated[str, typer.Option(help="Comma-separated model ids, one branch each.")],
    run: Annotated[bool, typer.Option("--run", help="Run all branches in parallel now.")] = False,
    sandbox: Annotated[str, typer.Option(help="docker | e2b | unsafe-local (with --run)")] = "docker",
) -> None:
    """Branch a capsule at a checkpoint into one capsule per model."""
    import subprocess
    import sys

    cap = open_capsule(name)
    try:
        kids = ops.fork(cap, checkpoint_id, [m.strip() for m in models.split(",") if m.strip()])
    except CapsuleError as e:
        fail(str(e))
    for k in kids:
        typer.echo(f"branch {k.manifest['name']}  model {k.manifest['model']}")
    if not run:
        typer.echo(f"run them with: capsoryn run <branch>   then: capsoryn compare {name}")
        return
    procs = [
        subprocess.Popen([sys.executable, "-m", "capsoryn", "run", k.manifest["name"],
                          "--sandbox", sandbox, "-q"],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for k in kids
    ]  # fmt: skip
    for k, p in zip(kids, procs, strict=True):
        out, _ = p.communicate()
        typer.echo(f"[{k.manifest['name']}] {out.strip().splitlines()[-1] if out.strip() else ''}")
    compare(name)


@app.command()
def compare(name: str, as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Compare a capsule's branches: acceptance, cost, steps, time, diff size."""
    cap = open_capsule(name)
    rows = ops.rank([ops.stats(b) for b in ops.branches(cap)])
    if as_json:
        typer.echo(ops.describe(rows))
        return
    if not rows:
        typer.echo(f"{name} has no branches")
        return
    typer.echo(f"{'branch':<24} {'model':<28} {'status':<10} {'accept':<6} {'steps':>5} "
               f"{'tokens':>7} {'cost':>8} {'time':>7}  diff")
    for i, r in enumerate(rows):
        acc = {True: "PASS", False: "FAIL", None: "-"}[r.passed]
        typer.echo(f"{r.name:<24} {r.model[:28]:<28} {r.status:<10} {acc:<6} {r.steps:>5} "
                   f"{r.tokens:>7} {r.cost_usd:>8.4f} {r.wall_s:>6.1f}s  "
                   f"{r.files_changed} files +{r.insertions} -{r.deletions}"
                   + ("   <- best" if i == 0 and r.passed else ""))


@app.command()
def promote(name: str, branch: str) -> None:
    """Make a branch's result the capsule's own (workspace, transcript, model)."""
    cap = open_capsule(name)
    try:
        rec = ops.promote(cap, branch)
    except CapsuleError as e:
        fail(str(e))
    typer.secho(f"{name} now at {rec['id']} from branch {branch}", fg="green")


@app.command("export")
def export_cmd(
    name: str,
    output: Annotated[Path | None, typer.Option("-o", "--output", help="Output .capsule file.")] = None,
) -> None:
    """Pack a capsule into one portable .capsule file (refuses if secrets are found)."""
    cap = open_capsule(name)
    out = output or Path(f"{name}.capsule")
    try:
        meta = portable.export(cap, out)
    except CapsuleError as e:
        fail(str(e))
    typer.secho(f"exported {name}: {len(meta['files'])} files -> {out} "
                f"({out.stat().st_size // 1024} KiB)", fg="green")


@app.command("import")
def import_cmd(
    path: Path,
    as_name: Annotated[str | None, typer.Option("--as", help="Import under a new name.")] = None,
) -> None:
    """Unpack a .capsule file, verifying every file's hash and the event chain."""
    try:
        cap = portable.import_(path, as_name)
    except CapsuleError as e:
        fail(str(e))
    m = cap.manifest
    typer.secho(f"imported {m['name']} ({m['status']}, head {m['head']}). "
                f"Continue with: capsoryn resume {m['name']}", fg="green")


@app.command()
def inspect(path: Path) -> None:
    """Show what is inside a .capsule file without importing it."""
    try:
        info = portable.inspect(path)
    except CapsuleError as e:
        fail(str(e))
    typer.echo(json.dumps(info, indent=2))


@app.command()
def serve(
    host: Annotated[str, typer.Option(help="Bind address.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Port.")] = 7777,
    allow_host: Annotated[list[str] | None, typer.Option(
        help="Local: another name or address the dashboard or API is opened under. Repeatable.")] = None,
    hosted: Annotated[bool, typer.Option("--hosted", help="Multi-user: sign-in, queue and limits.")] = False,
    domain: Annotated[str, typer.Option(help="Hosted: the site's domain for sign-in.")] = "localhost:3000",
    models: Annotated[str, typer.Option(help="Hosted: comma-separated models users may pick.")] = "",
    daily_cap: Annotated[float | None, typer.Option(help="Hosted: global USD spend cap per day.")] = None,
    allowance: Annotated[float | None, typer.Option(
        help="Hosted: USD each account may spend per day. Without it: granted credits.")] = None,
    run_cap: Annotated[float | None, typer.Option(help="Hosted: USD one run may spend.")] = None,
    runs_per_day: Annotated[int, typer.Option(help="Hosted: runs per account and day.")] = 10,
    concurrent: Annotated[int, typer.Option(help="Hosted: agents running at once; others wait.")] = 1,
    privy_app_id: Annotated[str, typer.Option(
        envvar="CAPSORYN_PRIVY_APP_ID", help="Hosted: sign in with this Privy app (email or wallet).")] = "",
) -> None:
    """Start the API the web dashboard talks to."""
    try:
        from .server import Config
        from .server import serve as run_server
    except ImportError:
        fail("the server needs: pip install 'capsoryn[server] @ git+https://github.com/capsoryn/capsoryn'")
    secret = os.environ.get("CAPSORYN_SESSION_SECRET", "")
    cfg = Config(hosted=hosted, base_home=home(), domain=domain,
                 allowed_models=[m.strip() for m in models.split(",") if m.strip()],
                 daily_cap_usd=daily_cap, cookie_secure=hosted and not domain.startswith("localhost"),
                 daily_allowance_usd=allowance, max_run_usd=run_cap, runs_per_day=runs_per_day,
                 max_concurrent=concurrent, privy_app_id=privy_app_id, allowed_hosts=allow_host or [])
    if secret:
        cfg.secret = secret.encode()
    if hosted and host not in ("127.0.0.1", "localhost") and not secret:
        fail("set CAPSORYN_SESSION_SECRET when serving hosted mode publicly")
    typer.echo(f"capsoryn API on http://{host}:{port} ({'hosted' if hosted else 'local'} mode, "
               f"data in {home()})")
    try:
        run_server(host, port, cfg)
    except ValueError as e:
        fail(str(e))


credits_app = typer.Typer(help="Hosted mode: manage prepaid, non-transferable credits.")
app.add_typer(credits_app, name="credits")


@credits_app.command("grant")
def credits_grant(address: str, usd: float, note: str = "") -> None:
    """Give a wallet credits (operator only)."""
    from .ledger import Ledger, LedgerError

    led = Ledger(home() / "ledger.db")
    try:
        led.grant(address, usd, note)
    except LedgerError as e:
        fail(str(e))
    typer.echo(f"{address}: balance ${led.balance(address):.4f}")


@credits_app.command("balance")
def credits_balance(address: str) -> None:
    """Show a wallet's balance and recent entries."""
    from .ledger import Ledger, LedgerError

    led = Ledger(home() / "ledger.db")
    try:
        typer.echo(f"balance ${led.balance(address):.4f}")
        for h in led.history(address, 10):
            where = f"{h['capsule'] or ''} {h['note'] or ''}"
            typer.echo(f"  {h['ts'][:19]} {h['kind']:<6} {h['delta_usd']:+.4f} {where}")
    except LedgerError as e:
        fail(str(e))
