"""Append-only, hash-chained event log (capsule-spec §6) and event roots (§10)."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .canonical import canonical_json, now, sha256_hex

GENESIS = "0" * 64


def event_hash(seq: int, ts: str, type_: str, data: dict, prev_hash: str) -> str:
    body = {"seq": seq, "ts": ts, "type": type_, "data": data, "prev_hash": prev_hash}
    return sha256_hex(canonical_json(body))


@dataclass
class VerifyResult:
    ok: bool
    count: int
    bad_seq: int | None = None
    reason: str = ""


class EventLog:
    def __init__(self, path: Path):
        self.path = path
        self._last: tuple[int, str] | None = None  # (seq, hash) cache

    def _tail(self) -> tuple[int, str]:
        if self._last is None:
            seq, h = -1, GENESIS
            if self.path.exists():
                for ev in self.read():
                    seq, h = ev["seq"], ev["hash"]
            self._last = (seq, h)
        return self._last

    def append(self, type_: str, data: dict[str, Any]) -> dict:
        seq, prev = self._tail()
        seq += 1
        ts = now()
        ev = {"seq": seq, "ts": ts, "type": type_, "data": data, "prev_hash": prev}
        ev["hash"] = event_hash(seq, ts, type_, data, prev)
        line = canonical_json(ev) + "\n"
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
        self._last = (seq, ev["hash"])
        return ev

    def read(self) -> list[dict]:
        if not self.path.exists():
            return []
        with open(self.path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def verify(self) -> VerifyResult:
        prev, expect_seq = GENESIS, 0
        try:
            events = self.read()
        except json.JSONDecodeError as e:
            return VerifyResult(False, 0, None, f"unparseable line: {e}")
        for ev in events:
            s = ev.get("seq")
            if s != expect_seq:
                return VerifyResult(False, len(events), s, f"expected seq {expect_seq}, got {s}")
            if ev.get("prev_hash") != prev:
                return VerifyResult(False, len(events), s, "prev_hash does not link to previous event")
            h = event_hash(s, ev["ts"], ev["type"], ev["data"], ev["prev_hash"])
            if h != ev.get("hash"):
                return VerifyResult(False, len(events), s, "hash mismatch (event was modified)")
            prev, expect_seq = h, expect_seq + 1
        return VerifyResult(True, len(events))


def merkle_root(hashes_hex: list[str]) -> str | None:
    """RFC 6962 Merkle tree hash over event hashes. None for an empty range."""
    if not hashes_hex:
        return None

    def mth(leaves: list[bytes]) -> bytes:
        if len(leaves) == 1:
            return hashlib.sha256(b"\x00" + leaves[0]).digest()
        k = 1
        while k * 2 < len(leaves):
            k *= 2
        return hashlib.sha256(b"\x01" + mth(leaves[:k]) + mth(leaves[k:])).digest()

    return mth([bytes.fromhex(h) for h in hashes_hex]).hex()
