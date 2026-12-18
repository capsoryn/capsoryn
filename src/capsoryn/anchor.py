"""Anchor checkpoint event roots on an EVM chain and verify them (capsule-spec §10).

Needs the `chain` extra: `pip install '.[chain]'`. Signing keys never touch the capsule: use an
encrypted Foundry keystore (you type its password) or CAPSORYN_ANCHOR_KEY for local tests.
"""

from __future__ import annotations

import getpass
import json
import os
from dataclasses import dataclass
from pathlib import Path

from . import checkpoint
from .canonical import now
from .capsule import Capsule, CapsuleError
from .events import merkle_root

ABI = [
    {"type": "function", "name": "anchor", "stateMutability": "nonpayable", "outputs": [],
     "inputs": [{"name": "capsuleId", "type": "bytes32"}, {"name": "checkpointId", "type": "bytes32"},
                {"name": "root", "type": "bytes32"}]},
    {"type": "event", "name": "Anchored", "anonymous": False, "inputs": [
        {"name": "capsuleId", "type": "bytes32", "indexed": True},
        {"name": "checkpointId", "type": "bytes32", "indexed": True},
        {"name": "root", "type": "bytes32", "indexed": False},
        {"name": "submitter", "type": "address", "indexed": True}]},
]  # fmt: skip

# Registry addresses are filled in once deployed; override with CAPSORYN_REGISTRY_<NETWORK>.
NETWORKS: dict[str, dict] = {
    "rh-testnet": {
        "chain_id": 46630,
        "rpc": "https://rpc.testnet.chain.robinhood.com",
        "explorer": "https://explorer.testnet.chain.robinhood.com",
        # capsoryn-contracts ReceiptRegistry, deployed 2026-12-17, source verified
        "registry": "0x07b3205dC7f1aC7C7fa8492445d9544B6553c2Cb",
    },
    "rh-mainnet": {
        "chain_id": 4663,
        "rpc": "https://rpc.mainnet.chain.robinhood.com",
        "explorer": "https://robinhoodchain.blockscout.com",
        "registry": "0x2a125dD8bE1FCA55ba5cfAf2BFAc815Afe1D9430",
    },
    "local": {"chain_id": 31337, "rpc": "http://127.0.0.1:8545", "explorer": None, "registry": None},
}


def network(name: str) -> dict:
    if name not in NETWORKS:
        raise CapsuleError(f"unknown network {name!r} (known: {', '.join(NETWORKS)})")
    net = {**NETWORKS[name], "name": name}
    env = name.upper().replace("-", "_")
    net["rpc"] = os.environ.get(f"CAPSORYN_RPC_{env}", net["rpc"])
    net["registry"] = os.environ.get(f"CAPSORYN_REGISTRY_{env}", net["registry"])
    if os.environ.get(f"CAPSORYN_CHAIN_ID_{env}"):
        net["chain_id"] = int(os.environ[f"CAPSORYN_CHAIN_ID_{env}"])
    if not net["registry"]:
        raise CapsuleError(f"no ReceiptRegistry address for {name}; set CAPSORYN_REGISTRY_{env}")
    return net


def capsule_id32(capsule_id: str) -> bytes:
    raw = bytes.fromhex(capsule_id)
    if len(raw) != 16:
        raise CapsuleError("capsule_id must be 16 bytes")
    return raw + b"\x00" * 16


def checkpoint_id32(cp_id: str) -> bytes:
    raw = cp_id.encode("ascii")
    if len(raw) > 32:
        raise CapsuleError("checkpoint id longer than 32 bytes")
    return raw + b"\x00" * (32 - len(raw))


def _w3(net: dict):
    try:
        from web3 import Web3
    except ImportError as e:
        raise CapsuleError(
            "anchoring needs: pip install 'capsoryn[chain] @ git+https://github.com/capsoryn/capsoryn'"
        ) from e
    w3 = Web3(Web3.HTTPProvider(net["rpc"], request_kwargs={"timeout": 30}))
    try:
        cid = w3.eth.chain_id
    except Exception as e:
        raise CapsuleError(f"cannot reach {net['name']} RPC {net['rpc']}: {e}") from e
    if cid != net["chain_id"]:
        raise CapsuleError(f"RPC reports chain {cid}, expected {net['chain_id']} for {net['name']}")
    return w3


def load_account(keystore: str | None):
    """Foundry keystore (prompting for its password) or CAPSORYN_ANCHOR_KEY."""
    from eth_account import Account

    if keystore:
        path = Path(keystore)
        if not path.exists():
            path = Path.home() / ".foundry" / "keystores" / keystore
        if not path.exists():
            raise CapsuleError(f"keystore not found: {keystore}")
        password = os.environ.get("CAPSORYN_KEYSTORE_PASSWORD") or getpass.getpass(
            f"password for keystore {path.name}: "
        )
        try:
            key = Account.decrypt(json.loads(path.read_text()), password)
        except ValueError:
            raise CapsuleError("wrong keystore password") from None
        return Account.from_key(key)
    key = os.environ.get("CAPSORYN_ANCHOR_KEY")
    if not key:
        raise CapsuleError("give --keystore NAME (Foundry keystore) or set CAPSORYN_ANCHOR_KEY")
    return Account.from_key(key)


def recomputed_root(cap: Capsule, record: dict) -> str | None:
    rng = record["events"]
    return merkle_root([e["hash"] for e in cap.events.read() if rng["from"] <= e["seq"] <= rng["to"]])


def _anchors_path(cap: Capsule) -> Path:
    return cap.root / "receipts" / "anchors.json"


def anchors(cap: Capsule) -> list[dict]:
    p = _anchors_path(cap)
    return json.loads(p.read_text()) if p.exists() else []


def anchor(cap: Capsule, cp_id: str | None, net_name: str, account) -> dict:
    net = network(net_name)
    with cap.lock():
        if not cap.events.verify().ok:
            raise CapsuleError("event log is broken; refusing to anchor it")
        cp_id = cp_id or cap.manifest["head"]
        if cp_id not in checkpoint.committed_ids(cap):
            raise CapsuleError(f"no committed checkpoint {cp_id!r}")
        record = checkpoint.load(cap, cp_id)
        root = recomputed_root(cap, record)
        if root != record["event_root"]:
            raise CapsuleError(f"{cp_id}: recorded event_root does not match the log")
        w3 = _w3(net)
        reg = w3.eth.contract(address=w3.to_checksum_address(net["registry"]), abi=ABI)
        fn = reg.functions.anchor(capsule_id32(cap.manifest["capsule_id"]), checkpoint_id32(cp_id),
                                  bytes.fromhex(root))
        tx = fn.build_transaction({
            "from": account.address, "nonce": w3.eth.get_transaction_count(account.address),
            "chainId": net["chain_id"],
        })  # fmt: skip
        signed = account.sign_transaction(tx)
        tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
        rcpt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=180)
        if rcpt["status"] != 1:
            raise CapsuleError(f"anchor transaction reverted: {tx_hash.hex()}")
        entry = {
            "checkpoint": cp_id, "event_root": root, "network": net["name"],
            "chain_id": net["chain_id"], "contract": reg.address,
            "tx_hash": "0x" + bytes(rcpt["transactionHash"]).hex().removeprefix("0x"),
            "block": rcpt["blockNumber"], "submitter": account.address, "anchored_at": now(),
        }  # fmt: skip
        p = _anchors_path(cap)
        p.parent.mkdir(exist_ok=True)
        cap._write_json("receipts/anchors.json", [*anchors(cap), entry])  # type: ignore[arg-type]
        cap.events.append("anchor", {k: entry[k] for k in ("checkpoint", "event_root", "chain_id",
                                                           "contract", "tx_hash", "block")})
        return entry


@dataclass
class AnchorCheck:
    checkpoint: str
    ok: bool
    reason: str
    tx_hash: str
    explorer: str | None


def verify_local(cap: Capsule) -> list[str]:
    """Problems with the hash chain or any checkpoint's event_root."""
    problems = []
    v = cap.events.verify()
    if not v.ok:
        problems.append(f"chain broken at seq {v.bad_seq}: {v.reason}")
        return problems
    for cp_id in checkpoint.committed_ids(cap):
        rec = checkpoint.load(cap, cp_id)
        if recomputed_root(cap, rec) != rec["event_root"]:
            problems.append(f"{cp_id}: event_root does not match the log")
    return problems


def verify_onchain(cap: Capsule) -> list[AnchorCheck]:
    out = []
    for a in anchors(cap):
        try:
            net = network(a["network"])
        except CapsuleError:
            net = {**NETWORKS.get(a["network"], {}), "name": a["network"], "registry": a["contract"]}
        link = f"{net['explorer']}/tx/{a['tx_hash']}" if net.get("explorer") else None
        try:
            w3 = _w3(net)
            rcpt = w3.eth.get_transaction_receipt(a["tx_hash"])
        except Exception as e:
            out.append(AnchorCheck(a["checkpoint"], False, f"cannot read tx: {e}", a["tx_hash"], link))
            continue
        from web3.logs import DISCARD

        reg = w3.eth.contract(address=w3.to_checksum_address(a["contract"]), abi=ABI)
        logs = [lg for lg in reg.events.Anchored().process_receipt(rcpt, errors=DISCARD)
                if lg["address"].lower() == a["contract"].lower()]
        want_cap = capsule_id32(cap.manifest["capsule_id"])
        want_cp = checkpoint_id32(a["checkpoint"])
        match = [lg for lg in logs if bytes(lg["args"]["capsuleId"]) == want_cap
                 and bytes(lg["args"]["checkpointId"]) == want_cp]
        if rcpt["status"] != 1 or not match:
            out.append(AnchorCheck(a["checkpoint"], False, "no matching Anchored event in tx",
                                   a["tx_hash"], link))
            continue
        onchain_root = bytes(match[0]["args"]["root"]).hex()
        try:
            local_root = recomputed_root(cap, checkpoint.load(cap, a["checkpoint"]))
        except CapsuleError as e:
            out.append(AnchorCheck(a["checkpoint"], False, str(e), a["tx_hash"], link))
            continue
        if onchain_root != local_root:
            out.append(AnchorCheck(a["checkpoint"], False,
                                   "local log differs from what was anchored", a["tx_hash"], link))
        elif match[0]["args"]["submitter"].lower() != a["submitter"].lower():
            out.append(AnchorCheck(a["checkpoint"], False, "submitter differs", a["tx_hash"], link))
        else:
            out.append(AnchorCheck(a["checkpoint"], True,
                                   f"matches block {rcpt['blockNumber']}", a["tx_hash"], link))
    return out
