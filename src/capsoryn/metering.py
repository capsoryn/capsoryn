"""Resource metering per capsule, from the event log (what was actually spent)."""

from __future__ import annotations

import os

from .capsule import Capsule


def meter(cap: Capsule, since_seq: int = 0) -> dict:
    """Totals from events with seq >= since_seq. Rolled-back steps still count: they cost money."""
    tokens_in = tokens_out = 0
    cost = 0.0
    sandbox_ms = 0
    model_calls = runs = 0
    for e in cap.events.read():
        if e["seq"] < since_seq:
            continue
        d = e["data"]
        if e["type"] == "model_call":
            model_calls += 1
            tokens_in += d.get("input_tokens", 0)
            tokens_out += d.get("output_tokens", 0)
            cost += d.get("cost_usd", 0.0)
        elif e["type"] == "tool_result":
            sandbox_ms += d.get("duration_ms", 0)
        elif e["type"] == "acceptance":
            sandbox_ms += d.get("duration_ms", 0)
        elif e["type"] == "run_started":
            runs += 1
    storage = 0
    for dirpath, _, files in os.walk(cap.root):
        for f in files:
            try:
                storage += os.lstat(os.path.join(dirpath, f)).st_size
            except OSError:
                pass
    return {
        "runs": runs,
        "model_calls": model_calls,
        "input_tokens": tokens_in,
        "output_tokens": tokens_out,
        "model_cost_usd": round(cost, 6),
        "sandbox_seconds": round(sandbox_ms / 1000, 3),
        "storage_bytes": storage,
    }
