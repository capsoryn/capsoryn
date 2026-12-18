import json
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from capsoryn.capsule import Capsule
from capsoryn.ledger import Ledger, LedgerError
from capsoryn.server import Config, create_app

EX = Path(__file__).parent.parent / "examples" / "add-feature"


def wait_idle(c, name, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        d = c.get(f"/api/capsules/{name}").json()
        if not d["running"] and d["status"] != "created":
            return d
        time.sleep(0.2)
    raise AssertionError("run did not finish")


@pytest.fixture
def local(capsoryn_home):
    return TestClient(create_app(Config(base_home=capsoryn_home)), base_url="http://127.0.0.1:7777")


def seed_example(home, name="web"):
    from capsoryn.capsule import HOME_OVERRIDE

    tok = HOME_OVERRIDE.set(home)
    try:
        cap = Capsule.create(name, json.loads((EX / "task.json").read_text()), "fake:fake-script.json")
        shutil.copyfile(EX / "fake-script.json", cap.root / "fake-script.json")
    finally:
        HOME_OVERRIDE.reset(tok)
    return cap


def test_local_flow(local, capsoryn_home):
    seed_example(capsoryn_home)
    assert local.get("/api/meta").json()["mode"] == "local"
    assert [c["name"] for c in local.get("/api/capsules").json()] == ["web"]
    assert local.post("/api/capsules/web/run", json={"sandbox": "unsafe-local"}).status_code == 202
    d = wait_idle(local, "web")
    assert d["status"] == "completed" and d["usage"]["model_calls"] == 5
    assert d["usage"]["sandbox_seconds"] > 0 and d["usage"]["storage_bytes"] > 0
    cps = local.get("/api/capsules/web/checkpoints").json()
    assert len(cps) == 6
    evs = local.get("/api/capsules/web/events", params={"after": 10}).json()
    assert evs[0]["seq"] == 11
    body = local.get("/api/capsules/web/stream", params={"follow": "false"}).text
    assert body.count("event: ev") == len(local.get("/api/capsules/web/events").json())
    assert "event: status" in body
    assert local.get("/api/capsules/web/verify").json()["ok"] is True
    assert local.post("/api/capsules/web/run", json={"sandbox": "unsafe-local"}).status_code == 409
    r = local.post("/api/capsules/web/restore", json={"checkpoint": "cp-0003"})
    assert r.status_code == 200 and local.get("/api/capsules/web").json()["head"] == "cp-0003"
    r = local.post("/api/capsules/web/fork", json={"checkpoint": "cp-0003",
                   "models": ["fake:fake-script.json", "fake:fake-script.json"], "run": True,
                   "sandbox": "unsafe-local"})
    assert r.json()["branches"] == ["web.b1", "web.b2"]
    wait_idle(local, "web.b1")
    wait_idle(local, "web.b2")
    rows = local.get("/api/capsules/web/compare").json()
    assert [x["passed"] for x in rows] == [True, True]
    assert local.post("/api/capsules/web/promote", json={"branch": "web.b1"}).status_code == 200
    assert local.get("/api/capsules/web").json()["status"] == "completed"


def test_local_rejects_bad_input(local, capsoryn_home):
    seed_example(capsoryn_home)
    assert local.get("/api/capsules/..%2Fetc").status_code in (400, 404)
    assert local.get("/api/capsules/nope").status_code == 404
    assert local.post("/api/capsules/web/run", json={"sandbox": "chroot"}).status_code == 400
    assert local.post("/api/capsules/web/restore", json={"checkpoint": "cp-9999"}).status_code == 400
    assert local.post("/api/capsules", json={"name": "Bad Name", "goal": "x"}).status_code == 400
    assert local.post("/api/capsules", json={"name": "fresh", "goal": "x"}).status_code == 201


@pytest.mark.parametrize("headers", [
    {"Host": "evil.example"},  # DNS rebinding straight at the API
    {"Host": "evil.example:7777"},
    {"Host": "localhost.evil.example"},
    {"Host": "127.0.0.1@evil.example"},
    {"Host": ""},
    {"X-Forwarded-Host": "evil.example:3000"},  # the same through the dashboard
    {"X-Forwarded-Host": "localhost, evil.example"},
    {"Origin": "https://evil.example"},  # a page on another site
    {"Origin": "null"},
])
def test_local_refuses_other_sites(local, capsoryn_home, headers):
    seed_example(capsoryn_home)
    for r in (local.get("/api/capsules", headers=headers),
              local.post("/api/capsules/web/run", json={"sandbox": "unsafe-local"}, headers=headers),
              local.post("/api/capsules/web/pause", headers=headers),
              local.request("DELETE", "/api/capsules/web", headers=headers)):
        assert r.status_code == 403 and "only answers on localhost" in r.json()["detail"]
    d = local.get("/api/capsules/web").json()
    assert d["status"] == "created" and not d["running"]


@pytest.mark.parametrize("headers", [
    {"Host": "localhost:7777"},
    {"Host": "LOCALHOST"},
    {"Host": "[::1]:7777"},
    {"X-Forwarded-Host": "localhost:3000", "Origin": "http://localhost:3000"},
    {"X-Forwarded-Host": "127.0.0.1:3000", "Origin": "http://127.0.0.1:3000"},
])
def test_local_answers_this_computer(local, headers):
    assert local.get("/api/capsules", headers=headers).status_code == 200


def test_local_allow_host(capsoryn_home):
    c = TestClient(create_app(Config(base_home=capsoryn_home, allowed_hosts=["Studio.lan"])),
                   base_url="http://studio.lan:7777")
    assert c.get("/api/capsules").status_code == 200
    assert c.get("/api/capsules", headers={"Origin": "http://evil.example"}).status_code == 403


# --------------------------------------------------------------------------- hosted


def siwe_message(addr, nonce, domain="app.capsoryn.test", chain=46630):
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (f"{domain} wants you to sign in with your Ethereum account:\n{addr}\n\n"
            f"Sign in to Capsoryn.\n\nURI: https://{domain}\nVersion: 1\nChain ID: {chain}\n"
            f"Nonce: {nonce}\nIssued At: {now}")


def login(c, acct, **kw):
    from eth_account.messages import encode_defunct

    nonce = c.get("/api/auth/nonce").json()["nonce"]
    msg = siwe_message(acct.address, nonce, **kw)
    sig = acct.sign_message(encode_defunct(text=msg)).signature.hex()
    return c.post("/api/auth/verify", json={"message": msg, "signature": sig}), msg, sig


@pytest.fixture
def hosted(capsoryn_home):
    cfg = Config(hosted=True, base_home=capsoryn_home, domain="app.capsoryn.test",
                 allowed_models=["fake"])
    return cfg


def test_hosted_auth_and_isolation(hosted):
    from eth_account import Account

    a, b = Account.create(), Account.create()
    ca = TestClient(create_app(hosted))
    assert ca.get("/api/capsules").status_code == 401
    r, msg, sig = login(ca, a)
    assert r.status_code == 200 and r.json()["address"] == a.address
    # replaying the same signed message fails: nonce is single-use
    assert ca.post("/api/auth/verify", json={"message": msg, "signature": sig}).status_code == 401
    assert login(TestClient(create_app(hosted)), a, domain="evil.test")[0].status_code == 401
    assert login(TestClient(create_app(hosted)), a, chain=1)[0].status_code == 401
    assert ca.get("/api/me").json()["credits_usd"] == 0
    assert ca.post("/api/capsules", json={"name": "mine", "goal": "g", "model": "fake"}).status_code == 201
    for bad_model in ("fake:/etc/passwd", "openai/gpt-5"):  # script paths, models not offered
        r = ca.post("/api/capsules", json={"name": "x", "goal": "g", "model": bad_model})
        assert r.status_code == 400
    cb = TestClient(ca.app)  # same server, second wallet
    login(cb, b)
    assert cb.get("/api/capsules").json() == []
    assert cb.get("/api/capsules/mine").status_code == 404
    assert ca.post("/api/credits/transfer", json={"to": b.address}).status_code == 403
    assert ca.post("/api/capsules/mine/run", json={"sandbox": "unsafe-local"}).status_code == 400
    assert ca.post("/api/capsules/mine/run", json={"sandbox": "docker"}).status_code == 402


@pytest.mark.docker
def test_hosted_run_debits_credits(hosted):
    from eth_account import Account

    a = Account.create()
    c = TestClient(create_app(hosted))
    login(c, a)
    Ledger(hosted.base_home / "ledger.db").grant(a.address, 1.0, "test")
    c.post("/api/capsules", json={"name": "paid", "goal": "say hi", "model": "fake",
                                   "acceptance": "true"})
    assert c.post("/api/capsules/paid/run", json={"sandbox": "docker"}).status_code == 202
    d = wait_idle(c, "paid")
    assert d["status"] == "completed"
    end = time.time() + 10
    while time.time() < end and c.get("/api/me").json()["credits_usd"] == 1.0:
        time.sleep(0.2)
    me = c.get("/api/me").json()
    assert 0 < me["credits_usd"] < 1.0 and me["history"][0]["kind"] == "debit"
    # user data lives in their own folder
    assert (hosted.base_home / "users" / a.address.lower() / "capsules" / "paid").exists()


def test_hosted_daily_cap(hosted):
    from eth_account import Account

    hosted.daily_cap_usd = 0.0
    a = Account.create()
    c = TestClient(create_app(hosted))
    login(c, a)
    Ledger(hosted.base_home / "ledger.db").grant(a.address, 1.0)
    c.post("/api/capsules", json={"name": "capped", "goal": "g", "model": "fake"})
    assert c.post("/api/capsules/capped/run", json={"sandbox": "docker"}).status_code == 503


def test_ledger_rules(tmp_path):
    led = Ledger(tmp_path / "l.db")
    addr = "0x" + "ab" * 20
    led.grant(addr, 2)
    led.debit(addr, 0.5, "c")
    assert led.balance(addr) == 1.5 and led.balance(addr.upper().replace("0X", "0x")) == 1.5
    assert not hasattr(led, "transfer")
    with pytest.raises(LedgerError):
        led.grant("not-an-address", 1)
    with pytest.raises(LedgerError):
        led.grant(addr, -1)


def test_short_runs_are_never_free():
    from capsoryn.server import charge_usd

    for usd in (1e-9, 1.4e-7, 4e-6, 0.0000015):
        assert charge_usd(usd) >= usd and charge_usd(usd) > 0
    assert charge_usd(2e-6) == 2e-6  # exact amounts are not bumped
    assert charge_usd(0) == 0


def test_stream_survives_the_capsule_leaving_and_coming_back(capsoryn_home):
    """A move replaces the folder while the dashboard watches; the same stream must carry on."""
    import asyncio

    cap = seed_example(capsoryn_home)
    app = create_app(Config(base_home=capsoryn_home))
    endpoint = next(r.endpoint for r in app.routes if getattr(r, "path", "") == "/api/capsules/{name}/stream")

    class Open:
        async def is_disconnected(self):
            return False

    async def scenario():
        from capsoryn.capsule import HOME_OVERRIDE

        HOME_OVERRIDE.set(capsoryn_home)
        body = (await endpoint("web", Open(), after=-1, follow=True, who=None)).body_iterator
        while "event: status" not in await anext(body):
            pass
        away = cap.root.with_name("away")
        cap.root.rename(away)
        waiting = asyncio.ensure_future(anext(body))
        await asyncio.sleep(1.2)  # at least one look while it is gone
        assert not waiting.done()
        away.rename(cap.root)
        cap.events.append("migrate", {"from": "elsewhere"})
        assert '"migrate"' in await asyncio.wait_for(waiting, 5)
        await body.aclose()

    asyncio.run(scenario())
