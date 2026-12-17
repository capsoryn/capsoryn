"""Fit a transcript into a model's context window.

The transcript on disk is never shortened. When it is too big for the current model,
the model gets a *view*: the system prompt and task, a summary of the middle written to
`state/summary.md`, and as many recent messages as fit. The summary is built from the
record itself (no extra model call), so it is deterministic and costs nothing.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from .gateway import text_of

TRIGGER = 0.75  # compact once the transcript passes this share of the window
TAIL = 0.5  # recent messages may use this share
SUMMARY = 0.15  # the summary may use this share
LINE = 160


def estimate_tokens(messages: list[dict]) -> int:
    return sum(len(json.dumps(m, ensure_ascii=False)) for m in messages) // 4 + 1


@dataclass
class View:
    messages: list[dict]
    compacted: int  # number of middle messages replaced by the summary
    summary: str | None


def _clip(s: str, n: int = LINE) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def summarize(middle: list[dict], max_chars: int) -> str:
    results = {m.get("tool_call_id"): text_of(m) for m in middle if m["role"] == "tool"}
    lines: list[str] = []
    for m in middle:
        if m["role"] == "assistant":
            who = m.get("model", "assistant")
            if text_of(m).strip():
                lines.append(f"- {who}: {_clip(text_of(m))}")
            for c in m.get("tool_calls", []):
                res = results.get(c["id"], "(no result recorded)")
                first = res.strip().splitlines()[0] if res.strip() else "(empty)"
                args = _clip(json.dumps(c["arguments"], ensure_ascii=False), 100)
                lines.append(f"  - {c['name']}({args}) -> {_clip(first, 100)}")
        elif m["role"] == "user":
            lines.append(f"- user: {_clip(text_of(m))}")
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = "…(earlier items omitted)\n" + text[-max_chars:]
    return text


def build_view(transcript: list[dict], max_input_tokens: int) -> View:
    if estimate_tokens(transcript) <= TRIGGER * max_input_tokens or len(transcript) <= 4:
        return View(transcript, 0, None)
    head = transcript[:2]  # system prompt + task
    rest = transcript[2:]

    budget = TAIL * max_input_tokens
    start, used = len(rest), 0
    while start > 0:
        cost = estimate_tokens([rest[start - 1]])
        if used + cost > budget:
            break
        used += cost
        start -= 1
    # Never begin the tail with tool results whose assistant call was cut off.
    while start < len(rest) and rest[start]["role"] == "tool":
        start += 1
    if start == 0:
        return View(transcript, 0, None)
    middle, tail = rest[:start], rest[start:]

    summary = summarize(middle, int(SUMMARY * max_input_tokens * 4))
    note = {
        "role": "user",
        "content": [{"type": "text", "text":
            "Summary of earlier work in this task (older messages were compacted to fit "
            "your context window; files in the workspace are complete and current):\n"
            + summary}],
        "ext": {"capsoryn_compacted": len(middle),
                "capsoryn_compacted_assistant_turns":
                    sum(1 for m in middle if m["role"] == "assistant")},
    }  # fmt: skip
    return View([*head, note, *tail], len(middle), summary)
