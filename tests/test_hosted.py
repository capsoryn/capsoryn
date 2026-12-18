"""Hosted mode against people who try to overspend, overfill or get in without signing in."""

import json
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import capsoryn.server as server
from capsoryn.ledger import Ledger
from capsoryn.sandbox import MAX_OUTPUT, DockerSandbox, WorkspaceFull, run_capped, tree_exceeds
from capsoryn.server import Config, create_app
from capsoryn.tools import command_timeout, execute

jwt = pytest.importorskip("jwt")
APP = "cmtestapp000000000000000"


@pytest.fixture
def keys():
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric import ec

    def pair():
        k = ec.generate_private_key(ec.SECP256R1())
        pem = k.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo)
        return k, pem.decode()

    return pair


def token(key, sub="did:privy:cmuser0000000001", alg="ES256", **kw):
    now = int(time.time())
    claims = {"sub": sub, "iss": "privy.io", "aud": APP, "iat": now, "exp": now + 3600, "sid": "s"} | kw
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key, algorithm=alg)


@pytest.fixture
def site(capsoryn_home, keys):
    key, pem = keys()

    def make(**kw):
        cfg = Config(hosted=True, base_home=capsoryn_home, domain="app.test", allowed_models=["fake"],
                     privy_app_id=APP, privy_public_key=pem, **({"daily_allowance_usd": 1.0} | kw))
        app = create_app(cfg)

        def person(sub="did:privy:cmuser0000000001"):
            c = TestClient(app)
            assert c.post("/api/auth/privy", json={"token": token(key, sub)}).status_code == 200
            return c

        return app, person

    make.key = key
    return make


class FakeRun:
    """Stands in for a run's process, so limits can be tested without running agents."""

    started: list = []
    hold = threading.Event()

    def __init__(self, cmd, env=None, **_):
        FakeRun.started.append(float(env["CAPSORYN_RUN_MAX_USD"]))
        assert "CAPSORYN_SESSION_SECRET" not in env
        self.done = False

    def poll(self):
        return 0 if self.done else None

    def wait(self, timeout=None):
        if not FakeRun.hold.wait(timeout or 30):
            raise subprocess.TimeoutExpired("run", timeout)
        self.done = True
        return 0


@pytest.fixture
def fake_runs(monkeypatch):
    FakeRun.started, FakeRun.hold = [], threading.Event()
    # only the server's own use of subprocess: git still has to work
    monkeypatch.setattr(server, "subprocess", SimpleNamespace(
        Popen=FakeRun, DEVNULL=subprocess.DEVNULL, TimeoutExpired=subprocess.TimeoutExpired))
    yield FakeRun
    FakeRun.hold.set()


def until(fn, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return False


def add(c, *names):
    for n in names:
        assert c.post("/api/capsules", json={"name": n, "goal": "g", "model": "fake"}).status_code == 201


def test_privy_sign_in_accepts_only_this_apps_valid_tokens(site, keys):
    app, person = site()
    c = TestClient(app)
    other, _ = keys()
    bad = [
        token(other),
        token(site.key, aud="cmotherapp00000000000000"),
        token(site.key, iss="evil.io"),
        token(site.key, exp=int(time.time()) - 60),
        token(site.key, exp=None),
        token(site.key, sub="did:privy:../../etc"),
        token(site.key, sub="0x" + "a" * 40),
        token("a-shared-secret-that-is-long-enough-32", alg="HS256"),
        jwt.encode({"sub": "did:privy:cmuser0000000001", "aud": APP, "iss": "privy.io"}, None, "none"),
        "junk",
    ]
    for t in bad:
        assert c.post("/api/auth/privy", json={"token": t}).status_code == 401
    assert c.get("/api/capsules").status_code == 401
    assert c.post("/api/capsules", json={"name": "x", "goal": "g"}).status_code == 401
    assert c.post("/api/auth/verify", json={"message": "m", "signature": "s"}).status_code == 404
    a, b = person(), person("did:privy:cmuser0000000002")
    add(a, "mine")
    assert b.get("/api/capsules").json() == [] and b.delete("/api/capsules/mine").status_code == 404
    assert a.get("/api/me").json()["credits_usd"] == 1.0


def test_runs_at_the_same_time_share_one_allowance(site, fake_runs):
    _, person = site(max_concurrent=3, max_run_usd=0.6)
    c = person()
    add(c, "a", "b", "c")
    assert [c.post(f"/api/capsules/{n}/run", json={}).status_code for n in "abc"] == [202] * 3
    assert until(lambda: c.get("/api/capsules/c").json()["notice"])
    assert until(lambda: len(fake_runs.started) == 2)  # the third can be refused before the second starts
    assert sorted(fake_runs.started) == pytest.approx([0.4, 0.6])
    assert "allowance" in c.get("/api/capsules/c").json()["notice"]


def test_everyone_together_stays_under_the_daily_cap(site, fake_runs):
    _, person = site(max_concurrent=4, daily_cap_usd=1.5)
    people = [person(f"did:privy:cmuser000000001{i}") for i in range(4)]
    for p in people:
        add(p, "x")
        p.post("/api/capsules/x/run", json={})
    assert until(lambda: len(fake_runs.started) == 2)
    time.sleep(0.2)
    assert sum(fake_runs.started) == pytest.approx(1.5)


def test_queue_order_cancel_and_delete(site, fake_runs):
    _, person = site()
    a, b = person(), person("did:privy:cmuser0000000002")
    add(a, "one", "two")
    add(b, "three")
    a.post("/api/capsules/one/run", json={})
    assert until(lambda: fake_runs.started)
    a.post("/api/capsules/two/run", json={})
    b.post("/api/capsules/three/run", json={})
    assert b.get("/api/capsules/three").json()["waiting"] == 2
    assert a.post("/api/capsules/two/run", json={}).status_code == 409
    assert a.delete("/api/capsules/one").status_code == 409  # running
    add(a, "four", "five")
    assert a.post("/api/capsules/four/run", json={}).status_code == 202
    assert a.post("/api/capsules/five/run", json={}).status_code == 429  # three at most per person
    assert a.post("/api/capsules/four/pause", json={}).status_code == 202
    assert a.post("/api/capsules/two/pause", json={}).status_code == 202
    assert b.get("/api/capsules/three").json()["waiting"] == 1
    assert b.delete("/api/capsules/three").status_code == 200
    assert b.get("/api/capsules").json() == []


def test_limits_on_agents_runs_and_sizes(site, fake_runs):
    fake_runs.hold.set()
    _, person = site(max_capsules=2, runs_per_day=2)
    c = person()
    add(c, "a", "b")
    assert c.post("/api/capsules", json={"name": "c", "goal": "g", "model": "fake"}).status_code == 409
    assert c.post("/api/capsules", json={"name": "d", "goal": "x" * 9000}).status_code == 422
    assert c.post("/api/capsules/a/fork", json={"checkpoint": "cp-0001", "models": []}).status_code == 422
    for _ in range(2):
        assert c.post("/api/capsules/a/run", json={}).status_code == 202
        assert until(lambda: not c.get("/api/capsules/a").json()["running"]
                     and c.get("/api/capsules/a").json()["waiting"] is None)
    assert c.post("/api/capsules/a/run", json={}).status_code == 429


def test_a_run_cut_off_by_a_restart_is_still_charged(capsoryn_home, site):
    _, person = site()
    c = person()
    add(c, "cut")
    who = "did:privy:cmuser0000000001"
    from capsoryn.capsule import Capsule

    cap = Capsule(capsoryn_home / "users" / "cmuser0000000001" / "capsules" / "cut")
    led = Ledger(capsoryn_home / "ledger.db")
    led.open_run(who, str(cap.root), len(cap.events.read()))
    cap.events.append("model_call", {"model": "m", "input_tokens": 1, "output_tokens": 1, "cost_usd": 0.25})
    site()  # the server starts again
    assert led.spent_today(who) == 0.25 and led.unsettled() == []
    site()
    assert led.spent_today(who) == 0.25  # once only


def test_hosted_refuses_models_it_cannot_price(capsoryn_home, monkeypatch):
    name = "gigachat/GigaChat-2-Max"
    with pytest.raises(ValueError, match="list of models"):
        create_app(Config(hosted=True, base_home=capsoryn_home))
    with pytest.raises(ValueError, match="no price"):
        create_app(Config(hosted=True, base_home=capsoryn_home, allowed_models=[name]))
    monkeypatch.setenv("CAPSORYN_PRICES", json.dumps({name: [8, 8]}))
    create_app(Config(hosted=True, base_home=capsoryn_home, allowed_models=[name]))


def test_command_time_and_output_are_bounded(monkeypatch):
    monkeypatch.setenv("CAPSORYN_MAX_COMMAND_S", "120")
    assert [command_timeout(v) for v in (None, 5, 1e9, float("nan"), float("inf"), -1, "x")] == [
        120, 5, 120, 120, 120, 120, 120]
    code, out = run_capped(["sh", "-c", "echo start; head -c 50000000 /dev/zero; echo end; exit 3"], 30)
    assert code == 3 and out.startswith("start") and out.rstrip().endswith("end")
    assert len(out) < MAX_OUTPUT + 100
    assert run_capped(["printf", "\\377ok"], 5)[1].endswith("ok")  # not text: no crash


def test_file_tools_do_not_wait_on_a_pipe(tmp_path):
    import os

    os.mkfifo(tmp_path / "pipe")
    t0 = time.time()
    for tool, args in (("read_file", {"path": "pipe"}), ("write_file", {"path": "pipe", "content": "x"})):
        assert not execute(tool, args, tmp_path, None).ok
    assert time.time() - t0 < 2


@pytest.mark.docker
def test_sandbox_stops_when_the_files_pass_the_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("CAPSORYN_CAPSULE_MAX_MB", "20")
    ws = tmp_path / "cap" / "workspace"
    ws.mkdir(parents=True)
    sb = DockerSandbox(ws, "python:3.12-slim")
    sb.start()
    try:
        assert sb.exec("echo x > /var/tmp/x").exit_code != 0  # nothing else on the disk is writable
        assert sb.exec("echo x > /tmp/x && echo y > y").exit_code == 0
        with pytest.raises(WorkspaceFull):
            sb.exec("head -c 40000000 /dev/zero > big; sleep 20")
    finally:
        sb.stop()
    assert tree_exceeds(ws, 10**12, 1) and not tree_exceeds(ws, 10**12, 2)
