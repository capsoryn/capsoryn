import json
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest

from capsoryn import anchor as anc
from capsoryn.agent import run
from capsoryn.capsule import Capsule, CapsuleError

pytestmark = pytest.mark.chain
ANVIL = shutil.which("anvil") or str(Path.home() / ".foundry" / "bin" / "anvil")
ART = json.loads((Path(__file__).parent / "data" / "ReceiptRegistry.json").read_text())
EX = Path(__file__).parent.parent / "examples" / "add-feature"


@pytest.fixture(scope="module")
def chain():
    if not Path(ANVIL).exists():
        pytest.skip("anvil not installed")
    from eth_account import Account
    from web3 import Web3

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen([ANVIL, "--port", str(port), "--silent"], stdout=subprocess.DEVNULL)
    url = f"http://127.0.0.1:{port}"
    w3 = Web3(Web3.HTTPProvider(url))
    for _ in range(100):
        try:
            _ = w3.eth.chain_id
            break
        except Exception:
            time.sleep(0.05)
    acct = Account.create()
    w3.provider.make_request("anvil_setBalance", [acct.address, hex(10**20)])
    tx = {"from": acct.address, "data": ART["bytecode"], "nonce": 0, "chainId": 31337,
          "gas": 1_000_000, "maxFeePerGas": 10**10, "maxPriorityFeePerGas": 1}
    h = w3.eth.send_raw_transaction(acct.sign_transaction(tx).raw_transaction)
    addr = w3.eth.wait_for_transaction_receipt(h)["contractAddress"]
    yield {"url": url, "registry": addr, "acct": acct, "w3": w3}
    proc.terminate()


@pytest.fixture
def local_net(chain, monkeypatch):
    monkeypatch.setenv("CAPSORYN_RPC_LOCAL", chain["url"])
    monkeypatch.setenv("CAPSORYN_REGISTRY_LOCAL", chain["registry"])
    return chain


def done_capsule(name="anch"):
    cap = Capsule.create(name, json.loads((EX / "task.json").read_text()), "fake:fake-script.json")
    shutil.copyfile(EX / "fake-script.json", cap.root / "fake-script.json")
    run(cap, sandbox_kind="unsafe-local")
    return cap


def test_ids_encoding():
    assert anc.capsule_id32("00" * 15 + "ff") == bytes(15) + b"\xff" + bytes(16)
    assert anc.checkpoint_id32("cp-0005") == b"cp-0005" + bytes(25)


def test_anchor_and_verify_onchain(local_net):
    cap = done_capsule()
    e = anc.anchor(cap, None, "local", local_net["acct"])
    assert e["checkpoint"] == cap.manifest["head"] and e["block"] > 0
    assert anc.anchors(cap)[0]["tx_hash"] == e["tx_hash"]
    assert cap.events.read()[-1]["type"] == "anchor"
    checks = anc.verify_onchain(cap)
    assert len(checks) == 1 and checks[0].ok, checks
    assert anc.verify_local(cap) == [] and cap.validate() == []


def test_tamper_after_anchor_is_detected(local_net):
    cap = done_capsule("tamp")
    anc.anchor(cap, "cp-0004", "local", local_net["acct"])
    p = cap.root / "events.jsonl"
    lines = p.read_text().splitlines()
    ev = json.loads(lines[8])
    ev["data"]["x"] = 1
    lines[8] = json.dumps(ev)
    p.write_text("\n".join(lines) + "\n")
    assert anc.verify_local(cap)  # hash chain catches it locally
    # Even if someone rewrites the whole chain consistently, the on-chain root disagrees.
    from capsoryn.events import EventLog, event_hash
    evs = [json.loads(x) for x in lines]
    prev = "0" * 64
    for e in evs:
        e["prev_hash"] = prev
        e["hash"] = prev = event_hash(e["seq"], e["ts"], e["type"], e["data"], prev)
    p.write_text("".join(json.dumps(e) + "\n" for e in evs))
    assert EventLog(p).verify().ok
    checks = anc.verify_onchain(cap)
    assert not checks[0].ok and "differs" in checks[0].reason


def test_wrong_chain_and_missing_registry(local_net, monkeypatch):
    cap = done_capsule("wrong")
    monkeypatch.setenv("CAPSORYN_CHAIN_ID_LOCAL", "1")
    with pytest.raises(CapsuleError, match="expected 1"):
        anc.anchor(cap, None, "local", local_net["acct"])
    monkeypatch.delenv("CAPSORYN_REGISTRY_LOCAL")
    with pytest.raises(CapsuleError, match="no ReceiptRegistry"):
        anc.anchor(cap, None, "local", local_net["acct"])


def test_keystore_account(tmp_path, monkeypatch):
    from eth_account import Account

    acct = Account.create()
    ks = tmp_path / "ks.json"
    ks.write_text(json.dumps(Account.encrypt(acct.key, "pw")))
    monkeypatch.setenv("CAPSORYN_KEYSTORE_PASSWORD", "pw")
    assert anc.load_account(str(ks)).address == acct.address
    monkeypatch.setenv("CAPSORYN_KEYSTORE_PASSWORD", "nope")
    with pytest.raises(CapsuleError, match="wrong keystore password"):
        anc.load_account(str(ks))


def test_consistent_forgery_passes_locally_but_not_onchain(local_net):
    """Rewrite history and every hash and root that depends on it: only the receipt catches it."""
    import hashlib

    from capsoryn.canonical import canonical_json
    from capsoryn.events import merkle_root

    cap = done_capsule("forged")
    anc.anchor(cap, None, "local", local_net["acct"])
    evs = cap.events.read()
    next(e for e in evs if e["type"] == "model_call")["data"]["output_tokens"] += 1  # the lie
    prev, hashes = "0" * 64, {}
    for e in evs:
        if e["type"] == "checkpoint":
            f = cap.root / "checkpoints" / f"{e['data']['id']}.json"
            rec = json.loads(f.read_text())
            rng = rec["events"]
            rec["event_root"] = merkle_root([hashes[s] for s in range(rng["from"], rng["to"] + 1)])
            f.write_text(json.dumps(rec))
            e["data"]["event_root"] = rec["event_root"]
        e["prev_hash"] = prev
        body = canonical_json({k: e[k] for k in ("seq", "ts", "type", "data", "prev_hash")})
        e["hash"] = hashlib.sha256(body if isinstance(body, bytes) else body.encode()).hexdigest()
        hashes[e["seq"]] = prev = e["hash"]
    (cap.root / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in evs))
    receipts = anc.anchors(cap)
    for r in receipts:
        rec = json.loads((cap.root / "checkpoints" / f"{r['checkpoint']}.json").read_text())
        r["event_root"] = rec["event_root"]
    (cap.root / "receipts" / "anchors.json").write_text(json.dumps(receipts))

    assert anc.verify_local(cap) == []  # nothing local can tell
    checks = anc.verify_onchain(cap)
    assert checks and not any(c.ok for c in checks)
