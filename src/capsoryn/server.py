"""HTTP API for the dashboard: `capsoryn serve`.

Local mode (default): binds 127.0.0.1, no login, your own CAPSORYN_HOME.
Hosted mode (--hosted): sign-in with Privy (email or wallet) or with Ethereum, one data
folder per account, Docker sandbox only, an allowlist of models, a queue that runs a few
agents at a time, and daily limits per account and for the whole server.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import SPEC_VERSION, __version__, checkpoint, ops
from . import anchor as anc
from .capsule import HOME_OVERRIDE, NAME_RE, Capsule, CapsuleError, capsules_dir, home
from .gateway import is_priced
from .ledger import Ledger
from .metering import meter
from .privy import PrivyError, PrivyVerifier
from .sandbox import cleanup_orphans
from .siwe import SESSION_TTL, SiweError, make_session, new_nonce, read_session, verify

COOKIE = "capsoryn_session"


@dataclass
class Config:
    hosted: bool = False
    base_home: Path = field(default_factory=home)
    domain: str = "localhost:3000"
    chain_ids: set[int] = field(default_factory=lambda: {46630, 4663})
    secret: bytes = field(default_factory=lambda: secrets.token_bytes(32))
    allowed_models: list[str] = field(default_factory=list)
    daily_cap_usd: float | None = None
    sandbox_usd_per_hour: float = 0.05
    cookie_secure: bool = False
    privy_app_id: str = ""
    privy_public_key: str | None = None  # PEM; fetched from Privy when empty
    # Per account and day. None: accounts spend credits the operator granted instead.
    daily_allowance_usd: float | None = None
    runs_per_day: int = 10
    max_run_usd: float | None = None
    max_run_s: int = 900
    max_steps: int = 30
    max_concurrent: int = 1
    max_waiting: int = 20
    max_waiting_per_user: int = 3
    max_capsules: int = 10
    min_free_gb: float = 3.0
    # Local mode: names a browser may reach this server by, besides localhost.
    allowed_hosts: list[str] = field(default_factory=list)


@dataclass
class Job:
    cap: Capsule
    user: str
    sandbox: str
    max_steps: int | None
    cap_usd: float = 0.0


# ------------------------------------------------------------------ request bodies


class NewCapsule(BaseModel):
    name: str = Field(max_length=64)
    goal: str = Field(min_length=1, max_length=8000)
    model: str = Field("fake", max_length=200)
    acceptance: str | None = Field(None, max_length=2000)


class RunBody(BaseModel):
    sandbox: str = "docker"
    max_steps: int | None = Field(None, ge=1, le=1000)


class RestoreBody(BaseModel):
    checkpoint: str


class SwitchBody(BaseModel):
    model: str


class ForkBody(BaseModel):
    checkpoint: str
    models: list[str] = Field(min_length=1, max_length=8)
    run: bool = False
    sandbox: str = "docker"


class PromoteBody(BaseModel):
    branch: str


class SiweBody(BaseModel):
    message: str = Field(max_length=4000)
    signature: str = Field(max_length=400)


class PrivyBody(BaseModel):
    token: str = Field(max_length=8000)


# ------------------------------------------------------------------ app


# What one hosted run may use, unless the operator's environment says otherwise.
HOSTED_LIMITS = {
    "CAPSORYN_CAPSULE_MAX_MB": "100",
    "CAPSORYN_CAPSULE_MAX_FILES": "5000",
    "CAPSORYN_MAX_COMMAND_S": "120",
    "CAPSORYN_SANDBOX_MEMORY": "512m",
    "CAPSORYN_MAX_INPUT_TOKENS": "32000",
}


def charge_usd(usd: float) -> float:
    """Round a cost up to the next micro-dollar. Rounding down would make short runs free."""
    return math.ceil(usd * 1e6 - 1e-9) / 1e6


class LocalOnly:
    """Refuse requests that a web page on another site makes through the user's browser.

    Local mode has no sign-in, so being on this computer is the only protection. A browser
    gives that away: any page can send requests to 127.0.0.1, and one that points its own
    domain name there (DNS rebinding) can read the answers too. Those requests still carry
    the page's name in Host or Origin. The dashboard passes on the name it was opened under
    in X-Forwarded-Host. Plain ASGI, so event streams aren't buffered.
    """

    NAMES = frozenset({"localhost", "127.0.0.1", "::1"})

    def __init__(self, app: Any, names: list[str]) -> None:
        self.app = app
        self.names = self.NAMES | {n.lower() for n in names}

    def _known(self, value: str) -> bool:
        try:
            return (urlsplit(value).hostname or "") in self.names
        except ValueError:
            return False

    def allows(self, headers: list[tuple[bytes, bytes]]) -> bool:
        hosts = 0
        for key, raw in headers:
            value = raw.decode("latin-1").strip()
            if key in (b"host", b"x-forwarded-host"):
                hosts += key == b"host"
                if not all(self._known(f"//{v.strip()}") for v in value.split(",")):
                    return False
            elif key == b"origin" and not self._known(value):
                return False
        return hosts > 0

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket") and not self.allows(scope["headers"]):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            res = JSONResponse({"detail": "this server only answers on localhost; to use another "
                                "name, start it with --allow-host NAME"}, 403)
            await res(scope, receive, send)
            return
        await self.app(scope, receive, send)


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or Config()
    app = FastAPI(title="Capsoryn", version=__version__)
    if not cfg.hosted:
        app.add_middleware(LocalOnly, names=cfg.allowed_hosts)
    ledger = Ledger(cfg.base_home / "ledger.db") if cfg.hosted else None
    procs: dict[str, subprocess.Popen] = {}
    procs_lock = threading.Lock()
    privy = PrivyVerifier(cfg.privy_app_id, cfg.privy_public_key) if cfg.privy_app_id else None
    waiting: deque[Job] = deque()
    active: dict[str, Job] = {}
    notices: dict[str, str] = {}
    wake = threading.Condition(procs_lock)
    if cfg.hosted:
        if not cfg.allowed_models:
            raise ValueError("hosted mode needs the list of models people may use")
        for mdl in cfg.allowed_models:
            if not is_priced(mdl):
                raise ValueError(f"no price known for {mdl}, so spending limits can't work; "
                                 "set CAPSORYN_PRICES")

    # -------------------------------------------------------------- identity

    async def user(request: Request) -> str | None:
        # async on purpose: the context var set here then carries into the sync endpoint.
        if not cfg.hosted:
            HOME_OVERRIDE.set(cfg.base_home)
            return None
        addr = read_session(request.cookies.get(COOKIE), cfg.secret)
        if not addr:
            raise HTTPException(401, "sign in first")
        HOME_OVERRIDE.set(cfg.base_home / "users" / addr.rsplit(":", 1)[-1])
        return addr

    def get_cap(name: str) -> Capsule:
        if not NAME_RE.match(name):
            raise HTTPException(400, "invalid capsule name")
        root = capsules_dir() / name
        if not (root / "manifest.json").exists():
            raise HTTPException(404, f"no capsule {name!r}")
        return Capsule(root)

    def check_model(model: str) -> None:
        if cfg.hosted:
            if model.startswith("fake:"):
                raise HTTPException(400, "script models are not available on the hosted service")
            if model not in cfg.allowed_models:
                raise HTTPException(400, f"model not offered here; choose one of {cfg.allowed_models}")

    def check_sandbox(kind: str) -> None:
        allowed = {"docker"} if cfg.hosted else {"docker", "e2b", "unsafe-local"}
        if kind not in allowed:
            raise HTTPException(400, f"sandbox must be one of {sorted(allowed)}")

    # -------------------------------------------------------------- runs

    def is_running_locked(cap: Capsule) -> bool:
        if str(cap.root) in active:  # also just before its process starts, and while it is charged
            return True
        p = procs.get(str(cap.root))
        return (p is not None and p.poll() is None) or cap.is_locked()

    def is_running(cap: Capsule) -> bool:
        with procs_lock:
            return is_running_locked(cap)

    def run_cmd(cap: Capsule, sandbox: str, max_steps: int | None) -> list[str]:
        cmd = [sys.executable, "-m", "capsoryn", "run", cap.root.name, "-q", "--sandbox", sandbox]
        return cmd + (["--max-steps", str(max_steps)] if max_steps else [])

    def start_run(cap: Capsule, addr: str | None, sandbox: str, max_steps: int | None) -> None:
        if is_running(cap):
            raise HTTPException(409, "already running")
        if cfg.hosted:
            assert addr is not None
            enqueue(Job(cap, addr, sandbox, min(max_steps or cfg.max_steps, cfg.max_steps)))
            return
        p = subprocess.Popen(run_cmd(cap, sandbox, max_steps),
                             env={**os.environ, "CAPSORYN_HOME": str(home())},
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with procs_lock:
            procs[str(cap.root)] = p
        threading.Thread(target=p.wait, daemon=True).start()

    # Hosted runs wait in one queue. What each may spend is set when it starts, from what is
    # left of every limit after the runs already going, so runs at the same time can't
    # together pass a limit that each would keep alone.

    def left(addr: str) -> tuple[float, str]:
        """USD this account may still spend now, and what to say if that is nothing."""
        assert ledger is not None
        held = [j for j in active.values()]
        mine = sum(j.cap_usd for j in held if j.user == addr)
        if cfg.daily_allowance_usd is not None:
            own = cfg.daily_allowance_usd - ledger.spent_today(addr) - mine
            why = "you have used up today's allowance; it starts again at midnight UTC"
        else:
            own, why = ledger.balance(addr) - mine, "no credits left"
        if cfg.daily_cap_usd is not None:
            all_ = cfg.daily_cap_usd - ledger.spent_today() - sum(j.cap_usd for j in held)
            if all_ < own:
                own, why = all_, ("everyone's daily budget for this service is used up; "
                                  "it starts again at midnight UTC")
        return own, why

    def position(root: str) -> int | None:
        with procs_lock:
            return next((i for i, j in enumerate(waiting, 1) if str(j.cap.root) == root), None)

    def enqueue(job: Job) -> None:
        assert ledger is not None
        root = str(job.cap.root)
        with wake:
            if root in active or any(str(j.cap.root) == root for j in waiting):
                raise HTTPException(409, "already running or waiting")
            if not active:
                usd, why = left(job.user)
                if usd <= 0:
                    raise HTTPException(503 if "everyone" in why else 402, why)
            mine = sum(j.user == job.user for j in [*waiting, *active.values()])
            if mine >= cfg.max_waiting_per_user:
                raise HTTPException(429, f"you already have {mine} agents running or waiting")
            if ledger.runs_today(job.user) + mine >= cfg.runs_per_day:
                raise HTTPException(429, f"you have used today's {cfg.runs_per_day} runs; "
                                         "they start again at midnight UTC")
            if len(waiting) >= cfg.max_waiting:
                raise HTTPException(503, "too many agents are waiting; try again later")
            if shutil.disk_usage(cfg.base_home).free < cfg.min_free_gb * 1e9:
                raise HTTPException(503, "the service is out of storage; try again later")
            notices.pop(root, None)
            waiting.append(job)
            wake.notify()

    def settle(run_id: int, cap: Capsule, start_seq: int) -> None:
        assert ledger is not None
        try:
            m = meter(cap, since_seq=start_seq)
        except (OSError, ValueError):
            m = {"model_cost_usd": 0.0, "sandbox_seconds": 0.0, "model_calls": 0}
        usd = m["model_cost_usd"] + m["sandbox_seconds"] / 3600 * cfg.sandbox_usd_per_hour
        ledger.settle_run(run_id, charge_usd(usd), cap.root.name,
                          f"{m['model_calls']} model calls, {m['sandbox_seconds']}s sandbox")

    def run_job(job: Job) -> None:
        assert ledger is not None
        cap, root = job.cap, str(job.cap.root)
        hidden = ("CAPSORYN_SESSION_SECRET",)
        env = {k: v for k, v in os.environ.items() if k not in hidden}
        env |= {"CAPSORYN_HOME": str(cap.root.parent.parent), "CAPSORYN_RUN_MAX_USD": str(job.cap_usd)}
        for k, v in HOSTED_LIMITS.items():
            env.setdefault(k, v)
        start_seq = len(cap.events.read())
        run_id = ledger.open_run(job.user, root, start_seq)
        p = subprocess.Popen(run_cmd(cap, job.sandbox, job.max_steps), env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with procs_lock:
            procs[root] = p
        try:
            p.wait(cfg.max_run_s)
        except subprocess.TimeoutExpired:
            notices[root] = f"Stopped: a run may take at most {cfg.max_run_s // 60} minutes."
            p.send_signal(signal.SIGINT)  # ends cleanly: logs the stop and removes the sandbox
            try:
                p.wait(30)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
                cleanup_orphans(cap.manifest["capsule_id"])
        settle(run_id, cap, start_seq)

    def worker() -> None:
        while True:
            with wake:
                while not waiting:
                    wake.wait()
                job = waiting.popleft()
                root = str(job.cap.root)
                usd, why = left(job.user)
                if usd <= 0:
                    notices[root] = f"Not started: {why}."
                    continue
                job.cap_usd = min(usd, cfg.max_run_usd or usd)
                active[root] = job
            try:
                run_job(job)
            except Exception as e:  # one broken capsule must not stop the queue
                print(f"run of {root} failed: {type(e).__name__}", file=sys.stderr)
                notices[root] = "The run could not start."
            finally:
                with wake:
                    active.pop(root, None)
                    procs.pop(root, None)

    if cfg.hosted:
        assert ledger is not None
        for run_id, root_, seq in ledger.unsettled():  # runs a dead server left behind
            old = Capsule(Path(root_))
            try:
                cleanup_orphans(old.manifest["capsule_id"])
            except (OSError, ValueError):
                pass
            settle(run_id, old, seq)
        for _ in range(cfg.max_concurrent):
            threading.Thread(target=worker, daemon=True).start()

    # -------------------------------------------------------------- summary helpers

    usage_cache: dict[str, tuple[Any, dict]] = {}

    def usage_of(cap: Capsule) -> dict:
        """meter() walks the capsule's files; do it again only when the log has grown."""
        st = cap.events.path.stat()
        key = (st.st_ino, st.st_size, st.st_mtime_ns)
        hit = usage_cache.get(str(cap.root))
        if hit is None or hit[0] != key:
            hit = (key, meter(cap))
            if len(usage_cache) > 5000:
                usage_cache.clear()
            usage_cache[str(cap.root)] = hit
        return hit[1]

    def summary(cap: Capsule) -> dict[str, Any]:
        m = cap.manifest
        return {
            "name": m["name"], "capsule_id": m["capsule_id"], "status": m["status"],
            "running": is_running(cap), "model": m["model"], "head": m["head"],
            "parent": m.get("parent"), "created_at": m["created_at"], "updated_at": m["updated_at"],
            "goal": cap.task.get("goal", ""), "usage": usage_of(cap),
            "anchors": len(anc.anchors(cap)),
            "waiting": position(str(cap.root)), "notice": notices.get(str(cap.root)),
        }  # fmt: skip

    # -------------------------------------------------------------- routes: meta & auth

    @app.get("/api/meta")
    def meta() -> dict:
        nets = {}
        for n in anc.NETWORKS:
            try:
                net = anc.network(n)
                nets[n] = {"chain_id": net["chain_id"], "explorer": net["explorer"],
                           "registry": net["registry"]}
            except CapsuleError:
                pass
        return {"version": __version__, "spec_version": SPEC_VERSION,
                "mode": "hosted" if cfg.hosted else "local", "networks": nets,
                "models": cfg.allowed_models, "privy_app_id": cfg.privy_app_id or None,
                "limits": limits() if cfg.hosted else None}

    def limits() -> dict:
        assert ledger is not None
        return {"daily_usd": cfg.daily_cap_usd, "spent_today_usd": ledger.spent_today(),
                "per_user_usd": cfg.daily_allowance_usd, "runs_per_day": cfg.runs_per_day,
                "max_run_usd": cfg.max_run_usd, "max_run_minutes": cfg.max_run_s // 60,
                "max_agents": cfg.max_capsules}

    @app.get("/api/auth/nonce")
    def nonce() -> dict:
        return {"nonce": new_nonce(), "domain": cfg.domain, "chain_ids": sorted(cfg.chain_ids)}

    @app.post("/api/auth/verify")
    def auth_verify(body: SiweBody, response: Response) -> dict:
        if privy:
            raise HTTPException(404, "sign in with Privy")
        try:
            addr = verify(body.message, body.signature, cfg.domain, cfg.chain_ids)
        except SiweError as e:
            raise HTTPException(401, str(e)) from None
        start_session(response, addr)
        return {"address": addr}

    def start_session(response: Response, who: str) -> None:
        response.set_cookie(COOKIE, make_session(who, cfg.secret), httponly=True,
                            samesite="strict", secure=cfg.cookie_secure, max_age=SESSION_TTL)

    @app.post("/api/auth/privy")
    def auth_privy(body: PrivyBody, response: Response) -> dict:
        if not privy:
            raise HTTPException(404, "Privy sign-in is not set up here")
        try:
            who = privy.verify(body.token)
        except PrivyError as e:
            raise HTTPException(401, str(e)) from None
        start_session(response, who)
        return {"address": who}

    @app.post("/api/auth/logout")
    def logout(response: Response) -> dict:
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.get("/api/me")
    def me(addr: str | None = Depends(user)) -> dict:
        if not cfg.hosted:
            return {"mode": "local", "address": None}
        assert ledger is not None and addr is not None
        if cfg.daily_allowance_usd is not None:
            credits = max(0.0, round(cfg.daily_allowance_usd - ledger.spent_today(addr), 6))
        else:
            credits = ledger.balance(addr)
        return {"mode": "hosted", "address": addr, "credits_usd": credits,
                "runs_today": ledger.runs_today(addr),
                "history": ledger.history(addr, 20)}

    @app.post("/api/credits/transfer")
    def transfer() -> None:
        raise HTTPException(403, "credits are bound to your wallet and cannot be transferred")

    # -------------------------------------------------------------- routes: capsules

    @app.get("/api/capsules")
    def list_capsules(_: str | None = Depends(user)) -> list[dict]:
        return [summary(c) for c in Capsule.list_all()]

    @app.post("/api/capsules", status_code=201)
    def create(body: NewCapsule, _: str | None = Depends(user)) -> dict:
        check_model(body.model)
        check_room(1)
        task: dict[str, Any] = {"goal": body.goal, "budget": {"max_steps": cfg.max_steps}}
        if body.acceptance:
            task["acceptance"] = {"command": body.acceptance, "timeout_s": 300}
        if NAME_RE.match(body.name) and (capsules_dir() / body.name).exists():
            raise HTTPException(400, f"you already have an agent called {body.name!r}")
        try:
            cap = Capsule.create(body.name, task, body.model)
        except CapsuleError as e:
            raise HTTPException(400, str(e)) from None
        return summary(cap)

    def check_room(n: int) -> None:
        if cfg.hosted and len(Capsule.list_all()) + n > cfg.max_capsules:
            raise HTTPException(409, f"you can keep {cfg.max_capsules} agents here, branches included; "
                                     "delete one first")

    @app.delete("/api/capsules/{name}")
    def delete(name: str, _: str | None = Depends(user)) -> dict:
        """Remove an agent and everything it made. There is no undo."""
        cap = get_cap(name)
        with wake:
            if str(cap.root) in active or is_running_locked(cap):
                raise HTTPException(409, "pause the agent before deleting it")
            for j in [j for j in waiting if str(j.cap.root) == str(cap.root)]:
                waiting.remove(j)
            gone = home() / f".deleted-{secrets.token_hex(6)}"
            cap.root.rename(gone)  # at once for everyone, then the slow part
            notices.pop(str(cap.root), None)
            usage_cache.pop(str(cap.root), None)
        for d, subs, _f in os.walk(gone):
            for s in subs:
                if not os.path.islink(os.path.join(d, s)):
                    os.chmod(os.path.join(d, s), 0o755)
        shutil.rmtree(gone, ignore_errors=True)
        return {"deleted": name}

    @app.get("/api/capsules/{name}")
    def detail(name: str, _: str | None = Depends(user)) -> dict:
        cap = get_cap(name)
        d = summary(cap)
        d["task"] = cap.task
        d["manifest"] = cap.manifest
        d["branches"] = [b.manifest["name"] for b in ops.branches(cap)]
        return d

    @app.get("/api/capsules/{name}/events")
    def events(name: str, after: int = -1, limit: int = 500, _: str | None = Depends(user)) -> list:
        return [e for e in get_cap(name).events.read() if e["seq"] > after][:limit]

    streams: dict[str, int] = {}

    @app.get("/api/capsules/{name}/stream")
    async def stream(name: str, request: Request, after: int = -1, follow: bool = True,
                     who: str | None = Depends(user)) -> StreamingResponse:
        cap = get_cap(name)
        key = who or ""
        if cfg.hosted and streams.get(key, 0) >= 6:
            raise HTTPException(429, "too many open pages; close one")

        def look(last: int, seen: Any) -> tuple[Any, list, Any]:
            """Read the log again only if its file changed."""
            st = cap.events.path.stat()
            now_ = (st.st_ino, st.st_size, st.st_mtime_ns)
            new = [] if now_ == seen else [e for e in cap.events.read() if e["seq"] > last]
            return now_, new, (cap.manifest["status"], is_running(cap))

        async def gen():
            streams[key] = streams.get(key, 0) + 1
            try:
                async for part in follow_log():
                    yield part
            finally:
                streams[key] -= 1
                if not streams[key]:
                    del streams[key]

        async def follow_log():
            last, status, idle, seen, away = after, None, 0, None, 0
            first = True
            while first or (follow and not await request.is_disconnected()):
                first = False
                try:
                    seen, new, s = look(last, seen)
                    away = 0
                except (OSError, ValueError, CapsuleError):
                    # moved away or being imported again: keep the stream and look again shortly
                    new, s, away = [], status, away + 1
                    if away > 600:
                        return  # gone for five minutes: deleted, not moving
                for e in new:
                    last = e["seq"]
                    yield f"event: ev\ndata: {json.dumps(e)}\n\n"
                if s is not None and s != status:
                    status = s
                    yield f"event: status\ndata: {json.dumps({'status': s[0], 'running': s[1]})}\n\n"
                idle = 0 if new else idle + 1
                if idle and idle % 30 == 0:
                    yield ": keep-alive\n\n"
                if follow:
                    await asyncio.sleep(0.5)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache, no-transform",
                                          "X-Accel-Buffering": "no"})

    @app.get("/api/capsules/{name}/transcript")
    def transcript(name: str, _: str | None = Depends(user)) -> list:
        return get_cap(name).transcript()

    @app.get("/api/capsules/{name}/checkpoints")
    def checkpoints(name: str, _: str | None = Depends(user)) -> list:
        return checkpoint.list_all(get_cap(name))

    @app.get("/api/capsules/{name}/compare")
    def compare(name: str, _: str | None = Depends(user)) -> list:
        return [r.__dict__ for r in ops.rank([ops.stats(b) for b in ops.branches(get_cap(name))])]

    @app.get("/api/capsules/{name}/verify")
    def verify_cap(name: str, onchain: bool = False, _: str | None = Depends(user)) -> dict:
        cap = get_cap(name)
        problems = anc.verify_local(cap)
        out: dict[str, Any] = {"ok": not problems, "problems": problems,
                               "events": len(cap.events.read()), "anchors": anc.anchors(cap)}
        if onchain:
            checks = anc.verify_onchain(cap)
            out["onchain"] = [c.__dict__ for c in checks]
            out["ok"] = out["ok"] and all(c.ok for c in checks)
        return out

    # -------------------------------------------------------------- routes: actions

    def act(fn):
        try:
            return fn()
        except CapsuleError as e:
            raise HTTPException(409 if "in use" in str(e) else 400, str(e)) from None

    @app.post("/api/capsules/{name}/run", status_code=202)
    def run_cap(name: str, body: RunBody, addr: str | None = Depends(user)) -> dict:
        check_sandbox(body.sandbox)
        cap = get_cap(name)
        if cap.manifest["status"] == "completed":
            raise HTTPException(409, "already completed")
        start_run(cap, addr, body.sandbox, body.max_steps)
        return {"started": True}

    @app.post("/api/capsules/{name}/pause", status_code=202)
    def pause_cap(name: str, _: str | None = Depends(user)) -> dict:
        cap = get_cap(name)
        with wake:
            job = next((j for j in waiting if j.cap.root == cap.root), None)
            if job:
                waiting.remove(job)
                return {"pause_requested": True}
        if not is_running(cap):
            raise HTTPException(409, "not running")
        (cap.root / ".pause").touch()
        return {"pause_requested": True}

    @app.post("/api/capsules/{name}/restore")
    def restore(name: str, body: RestoreBody, _: str | None = Depends(user)) -> dict:
        cap = get_cap(name)

        def do() -> dict:
            with cap.lock():
                return checkpoint.restore(cap, body.checkpoint)

        return act(do)

    @app.post("/api/capsules/{name}/switch")
    def switch(name: str, body: SwitchBody, _: str | None = Depends(user)) -> dict:
        check_model(body.model)
        cap = get_cap(name)
        return {"model": act(lambda: ops.switch(cap, body.model))}

    @app.post("/api/capsules/{name}/fork")
    def fork(name: str, body: ForkBody, addr: str | None = Depends(user)) -> dict:
        for m in body.models:
            check_model(m)
        check_sandbox(body.sandbox)
        cap = get_cap(name)
        check_room(len(body.models))
        kids = act(lambda: ops.fork(cap, body.checkpoint, body.models))
        if body.run:
            for k in kids:
                start_run(k, addr, body.sandbox, None)
        return {"branches": [k.manifest["name"] for k in kids]}

    @app.post("/api/capsules/{name}/promote")
    def promote(name: str, body: PromoteBody, _: str | None = Depends(user)) -> dict:
        if not NAME_RE.match(body.branch):
            raise HTTPException(400, "invalid branch name")
        cap = get_cap(name)
        return act(lambda: ops.promote(cap, body.branch))

    return app


def serve(host: str, port: int, cfg: Config) -> None:
    import uvicorn

    uvicorn.run(create_app(cfg), host=host, port=port, log_level="warning")
