"""HTTP API for the dashboard: `capsoryn serve`.

Local mode (default): binds 127.0.0.1, no login, your own CAPSORYN_HOME.
Hosted mode (--hosted): Sign-In with Ethereum, one data folder per wallet, credits
ledger, Docker sandbox only, an allowlist of models and a global daily spend cap.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import secrets
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from . import SPEC_VERSION, __version__, checkpoint, ops
from . import anchor as anc
from .capsule import HOME_OVERRIDE, NAME_RE, Capsule, CapsuleError, capsules_dir, home
from .ledger import Ledger
from .metering import meter
from .siwe import SiweError, make_session, new_nonce, read_session, verify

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


# ------------------------------------------------------------------ request bodies


class NewCapsule(BaseModel):
    name: str
    goal: str
    model: str = "fake"
    acceptance: str | None = None


class RunBody(BaseModel):
    sandbox: str = "docker"
    max_steps: int | None = None


class RestoreBody(BaseModel):
    checkpoint: str


class SwitchBody(BaseModel):
    model: str


class ForkBody(BaseModel):
    checkpoint: str
    models: list[str]
    run: bool = False
    sandbox: str = "docker"


class PromoteBody(BaseModel):
    branch: str


class SiweBody(BaseModel):
    message: str
    signature: str


# ------------------------------------------------------------------ app


def charge_usd(usd: float) -> float:
    """Round a cost up to the next micro-dollar. Rounding down would make short runs free."""
    return math.ceil(usd * 1e6 - 1e-9) / 1e6


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or Config()
    app = FastAPI(title="Capsoryn", version=__version__)
    ledger = Ledger(cfg.base_home / "ledger.db") if cfg.hosted else None
    procs: dict[str, subprocess.Popen] = {}
    procs_lock = threading.Lock()

    # -------------------------------------------------------------- identity

    async def user(request: Request) -> str | None:
        # async on purpose: the context var set here then carries into the sync endpoint.
        if not cfg.hosted:
            HOME_OVERRIDE.set(cfg.base_home)
            return None
        addr = read_session(request.cookies.get(COOKIE), cfg.secret)
        if not addr:
            raise HTTPException(401, "sign in with your wallet first")
        HOME_OVERRIDE.set(cfg.base_home / "users" / addr)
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
            if cfg.allowed_models and model not in cfg.allowed_models:
                raise HTTPException(400, f"model not offered here; choose one of {cfg.allowed_models}")

    def check_sandbox(kind: str) -> None:
        allowed = {"docker"} if cfg.hosted else {"docker", "e2b", "unsafe-local"}
        if kind not in allowed:
            raise HTTPException(400, f"sandbox must be one of {sorted(allowed)}")

    # -------------------------------------------------------------- runs

    def is_running(cap: Capsule) -> bool:
        with procs_lock:
            p = procs.get(str(cap.root))
        if p is not None and p.poll() is None:
            return True
        return cap.is_locked()

    def start_run(cap: Capsule, addr: str | None, sandbox: str, max_steps: int | None) -> None:
        if is_running(cap):
            raise HTTPException(409, "already running")
        env = {**os.environ, "CAPSORYN_HOME": str(home())}
        if cfg.hosted:
            assert ledger is not None and addr is not None
            bal = ledger.balance(addr)
            if bal <= 0:
                raise HTTPException(402, "no credits left")
            if cfg.daily_cap_usd is not None and ledger.spent_today() >= cfg.daily_cap_usd:
                raise HTTPException(503, "the service's daily budget is used up; try tomorrow")
            env["CAPSORYN_RUN_MAX_USD"] = str(bal)
        cmd = [sys.executable, "-m", "capsoryn", "run", cap.root.name, "-q", "--sandbox", sandbox]
        if max_steps:
            cmd += ["--max-steps", str(max_steps)]
        start_seq = len(cap.events.read())
        p = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with procs_lock:
            procs[str(cap.root)] = p

        def settle() -> None:
            p.wait()
            if ledger is not None and addr is not None:
                m = meter(cap, since_seq=start_seq)
                usd = m["model_cost_usd"] + m["sandbox_seconds"] / 3600 * cfg.sandbox_usd_per_hour
                ledger.debit(addr, charge_usd(usd), cap.root.name,
                             f"{m['model_calls']} model calls, {m['sandbox_seconds']}s sandbox")

        threading.Thread(target=settle, daemon=True).start()

    # -------------------------------------------------------------- summary helpers

    def summary(cap: Capsule) -> dict[str, Any]:
        m = cap.manifest
        return {
            "name": m["name"], "capsule_id": m["capsule_id"], "status": m["status"],
            "running": is_running(cap), "model": m["model"], "head": m["head"],
            "parent": m.get("parent"), "created_at": m["created_at"], "updated_at": m["updated_at"],
            "goal": cap.task.get("goal", ""), "usage": meter(cap),
            "anchors": len(anc.anchors(cap)),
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
                "models": cfg.allowed_models}

    @app.get("/api/auth/nonce")
    def nonce() -> dict:
        return {"nonce": new_nonce(), "domain": cfg.domain, "chain_ids": sorted(cfg.chain_ids)}

    @app.post("/api/auth/verify")
    def auth_verify(body: SiweBody, response: Response) -> dict:
        try:
            addr = verify(body.message, body.signature, cfg.domain, cfg.chain_ids)
        except SiweError as e:
            raise HTTPException(401, str(e)) from None
        response.set_cookie(COOKIE, make_session(addr, cfg.secret), httponly=True,
                            samesite="strict", secure=cfg.cookie_secure, max_age=7 * 24 * 3600)
        return {"address": addr}

    @app.post("/api/auth/logout")
    def logout(response: Response) -> dict:
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.get("/api/me")
    def me(addr: str | None = Depends(user)) -> dict:
        if not cfg.hosted:
            return {"mode": "local", "address": None}
        assert ledger is not None and addr is not None
        return {"mode": "hosted", "address": addr, "credits_usd": ledger.balance(addr),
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
        task: dict[str, Any] = {"goal": body.goal, "budget": {"max_steps": 30}}
        if body.acceptance:
            task["acceptance"] = {"command": body.acceptance, "timeout_s": 300}
        try:
            cap = Capsule.create(body.name, task, body.model)
        except CapsuleError as e:
            raise HTTPException(400, str(e)) from None
        return summary(cap)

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

    @app.get("/api/capsules/{name}/stream")
    async def stream(name: str, request: Request, after: int = -1, follow: bool = True,
                     _: str | None = Depends(user)) -> StreamingResponse:
        cap = get_cap(name)

        async def gen():
            last, status, idle = after, None, 0
            first = True
            while first or (follow and not await request.is_disconnected()):
                first = False
                try:
                    new = [e for e in cap.events.read() if e["seq"] > last]
                    s = (cap.manifest["status"], is_running(cap))
                except (OSError, ValueError, CapsuleError):
                    # moved away or being imported again: keep the stream and look again shortly
                    new, s = [], status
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
