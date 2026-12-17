"""Off-chain credits ledger for a hosted service.

Credits are prepaid compute/inference allowance in USD. They are bound to one wallet
address and are NON-TRANSFERABLE: this module has no transfer operation, by design.
Every change is an append-only row; the balance is the sum.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path

_LOCK = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  address TEXT NOT NULL,
  delta_usd REAL NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('grant', 'debit', 'refund')),
  capsule TEXT,
  note TEXT
);
CREATE INDEX IF NOT EXISTS entries_address ON entries(address);
"""


class LedgerError(Exception):
    pass


class Ledger:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript(SCHEMA)

    def _db(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.execute("PRAGMA journal_mode=WAL")
        return db

    @staticmethod
    def _addr(address: str) -> str:
        a = address.lower()
        if not (a.startswith("0x") and len(a) == 42 and all(c in "0123456789abcdef" for c in a[2:])):
            raise LedgerError(f"not an address: {address!r}")
        return a

    def _add(self, address: str, delta: float, kind: str, capsule: str | None, note: str | None) -> None:
        ts = datetime.now(UTC).isoformat()
        with _LOCK, self._db() as db:
            db.execute(
                "INSERT INTO entries (ts, address, delta_usd, kind, capsule, note) VALUES (?,?,?,?,?,?)",
                (ts, self._addr(address), delta, kind, capsule, note),
            )

    def grant(self, address: str, usd: float, note: str = "") -> None:
        if usd <= 0:
            raise LedgerError("grant must be positive")
        self._add(address, usd, "grant", None, note)

    def debit(self, address: str, usd: float, capsule: str, note: str = "") -> None:
        if usd < 0:
            raise LedgerError("debit must not be negative")
        if usd:
            self._add(address, -usd, "debit", capsule, note)

    def balance(self, address: str) -> float:
        with self._db() as db:
            (v,) = db.execute("SELECT COALESCE(SUM(delta_usd), 0) FROM entries WHERE address=?",
                              (self._addr(address),)).fetchone()
        return round(v, 6)

    def spent_today(self) -> float:
        day = datetime.now(UTC).date().isoformat()
        with self._db() as db:
            (v,) = db.execute("SELECT COALESCE(-SUM(delta_usd), 0) FROM entries "
                              "WHERE kind='debit' AND ts >= ?", (day,)).fetchone()
        return round(v, 6)

    def history(self, address: str, limit: int = 100) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT ts, delta_usd, kind, capsule, note FROM entries WHERE address=? "
                              "ORDER BY id DESC LIMIT ?", (self._addr(address), limit)).fetchall()
        return [dict(zip(("ts", "delta_usd", "kind", "capsule", "note"), r, strict=True)) for r in rows]
