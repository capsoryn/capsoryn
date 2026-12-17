"""Model gateway: provider-neutral transcript in, one assistant turn out.

`fake` / `fake:<script.json>` are deterministic scripted models for tests and demos
(no network, no cost). Everything else goes through LiteLLM.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ModelTurn:
    text: str
    tool_calls: list[ToolCall]
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    finish: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


class ModelError(Exception):
    pass


DEFAULT_CONTEXT = 128_000


class Model(Protocol):
    name: str
    max_input_tokens: int

    def complete(self, transcript: list[dict], tools: list[dict]) -> ModelTurn: ...


def text_of(msg: dict) -> str:
    return "".join(p.get("text", "") for p in msg.get("content", []) if p.get("type") == "text")


# --------------------------------------------------------------------------- fake


class FakeModel:
    """Replays a script: step N answers the N-th assistant turn of the transcript.

    Because the step comes from the transcript itself, a resumed or migrated capsule
    continues exactly where it stopped. Script format:
      [{"text": "...", "tool_calls": [{"name": "write_file", "arguments": {...}}]}, ...]
    Past the end of the script, the model calls `finish`.
    """

    def __init__(self, name: str, script: list[dict] | dict | None = None):
        self.name = name
        self.max_input_tokens = 1_000_000
        if isinstance(script, dict):  # {"context_tokens": N, "steps": [...]}
            self.max_input_tokens = int(script.get("context_tokens", self.max_input_tokens))
            script = script.get("steps", [])
        self.script = script or []

    @classmethod
    def from_id(cls, model_id: str, base_dir: Path | None = None) -> FakeModel:
        _, _, path = model_id.partition(":")
        if not path:
            return cls(model_id)
        p = Path(path)
        if not p.is_absolute() and base_dir is not None and (base_dir / p).exists():
            p = base_dir / p
        try:
            return cls(model_id, json.loads(p.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError) as e:
            raise ModelError(f"cannot load fake model script {p}: {e}") from e

    def complete(self, transcript: list[dict], tools: list[dict]) -> ModelTurn:
        # Count turns hidden by context compaction too, so the script position is stable.
        step = sum(1 for m in transcript if m["role"] == "assistant") + sum(
            m.get("ext", {}).get("capsoryn_compacted_assistant_turns", 0) for m in transcript
        )
        if step < len(self.script):
            s = self.script[step]
        else:
            s = {"text": "Done.", "tool_calls": [{"name": "finish", "arguments": {"summary": "done"}}]}
        calls = [
            ToolCall(id=f"call_{step}_{i}", name=c["name"], arguments=c.get("arguments", {}))
            for i, c in enumerate(s.get("tool_calls", []))
        ]
        size = sum(len(text_of(m)) for m in transcript)
        return ModelTurn(
            text=s.get("text", ""),
            tool_calls=calls,
            model=self.name,
            input_tokens=size // 4,
            output_tokens=len(json.dumps(s)) // 4,
            finish="tool_calls" if calls else "stop",
        )


# --------------------------------------------------------------------------- litellm


def to_openai_messages(transcript: list[dict]) -> list[dict]:
    """Provider-neutral transcript -> OpenAI chat format (LiteLLM's lingua franca)."""
    out: list[dict] = []
    for m in transcript:
        role = m["role"]
        if role == "assistant":
            msg: dict[str, Any] = {"role": "assistant", "content": text_of(m) or None}
            if m.get("tool_calls"):
                msg["tool_calls"] = [
                    {
                        "id": c["id"],
                        "type": "function",
                        "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])},
                    }
                    for c in m["tool_calls"]
                ]
            out.append(msg)
        elif role == "tool":
            out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": text_of(m)})
        else:
            out.append({"role": role, "content": text_of(m)})
    return out


def to_openai_tools(tools: list[dict]) -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["parameters"],
            },
        }
        for t in tools
    ]


class LiteLLMModel:
    def __init__(self, name: str):
        self.name = name
        self.max_input_tokens = DEFAULT_CONTEXT
        try:
            import litellm

            info = litellm.get_model_info(name)
            self.max_input_tokens = int(info.get("max_input_tokens") or DEFAULT_CONTEXT)
        except Exception:
            pass  # unknown to LiteLLM's table: keep the conservative default

    def complete(self, transcript: list[dict], tools: list[dict]) -> ModelTurn:
        import litellm  # heavy import; only when a real model is used

        litellm.suppress_debug_info = True
        t0 = time.monotonic()
        try:
            resp = litellm.completion(
                model=self.name,
                messages=to_openai_messages(transcript),
                tools=to_openai_tools(tools),
                tool_choice="auto",
            )
        except Exception as e:  # provider errors vary widely; normalise them
            raise ModelError(f"{type(e).__name__}: {e}") from e
        latency = int((time.monotonic() - t0) * 1000)
        choice = resp.choices[0]
        msg = choice.message
        calls = []
        for i, c in enumerate(msg.tool_calls or []):
            try:
                args = json.loads(c.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {"_raw": c.function.arguments}
            if not isinstance(args, dict):
                args = {"_value": args}
            calls.append(ToolCall(id=c.id or f"call_{i}", name=c.function.name, arguments=args))
        usage = getattr(resp, "usage", None)
        try:
            cost = float(litellm.completion_cost(completion_response=resp) or 0.0)
        except Exception:
            cost = 0.0
        return ModelTurn(
            text=msg.content or "",
            tool_calls=calls,
            model=self.name,
            input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(usage, "completion_tokens", 0) or 0,
            cost_usd=cost,
            latency_ms=latency,
            finish=choice.finish_reason or "",
        )


def get_model(model_id: str, base_dir: Path | None = None) -> Model:
    if model_id == "fake" or model_id.startswith("fake:"):
        return FakeModel.from_id(model_id, base_dir)
    return LiteLLMModel(model_id)
