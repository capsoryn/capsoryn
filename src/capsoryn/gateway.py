"""Model gateway: provider-neutral transcript in, one assistant turn out.

`fake` / `fake:<script.json>` are deterministic scripted models for tests and demos
(no network, no cost). Everything else goes through LiteLLM.
"""

from __future__ import annotations

import ast
import base64
import hashlib
import json
import os
import re
import time
import warnings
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
DEFAULT_MODEL_TIMEOUT_S = 300  # a hung provider call fails the step instead of stalling the run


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


# GigaChat (Sber) serves certificates from the Russian Trusted Root CA, which public trust
# stores don't include. LiteLLM's GigaChat login turns certificate checks off; we turn them
# back on, trusting this root for GigaChat calls only. The file ships in the package and
# its SHA-256 (DER) is pinned here. CAPSORYN_GIGACHAT_CA may point at another PEM bundle.
GIGACHAT_ROOT_SHA256 = "d26d2d0231b7c39f92cc738512ba54103519e4405d68b5bd703e9788ca8ecf31"
GIGACHAT_ROOT = Path(__file__).parent / "certs" / "russian_trusted_root_ca.pem"


def is_gigachat(model_id: str) -> bool:
    return model_id.lower().startswith("gigachat/")


def gigachat_ca() -> str:
    """Path of the CA bundle GigaChat calls verify against."""
    override = os.environ.get("CAPSORYN_GIGACHAT_CA")
    if override:
        if not Path(override).is_file():
            raise ModelError(f"CAPSORYN_GIGACHAT_CA is not a file: {override}")
        return override
    pem = GIGACHAT_ROOT.read_text()
    m = re.search(r"-----BEGIN CERTIFICATE-----(.+?)-----END CERTIFICATE-----", pem, re.S)
    der = base64.b64decode("".join(m.group(1).split())) if m else b""
    if hashlib.sha256(der).hexdigest() != GIGACHAT_ROOT_SHA256:
        raise ModelError(f"{GIGACHAT_ROOT} does not match the pinned Russian Trusted Root CA")
    return str(GIGACHAT_ROOT)


def secure_gigachat_login(ca: str) -> None:
    """Make LiteLLM's GigaChat token request verify certificates against `ca`.

    The token request carries the long-lived authorization key, so if this LiteLLM
    version doesn't have the hook we patch, refuse rather than send it unverified.
    """
    try:
        from litellm.llms.custom_httpx.http_handler import get_httpx_client
        from litellm.llms.gigachat import authenticator
    except ImportError as e:
        raise ModelError(f"this LiteLLM has no GigaChat support: {e}") from e
    if not callable(getattr(authenticator, "_get_http_client", None)):
        raise ModelError("unknown LiteLLM GigaChat login code: refusing to send credentials unverified")
    authenticator._get_http_client = lambda: get_httpx_client(params={"ssl_verify": ca})


# A whole file sent as one Python string literal: """\n...\n""" and often a stray comma after it.
_WRAPPED_FILE = re.compile(r'''\s*("""|\'\'\')(\\n[^\n]*)\1\s*,?\s*''')


def _unwrap_file(v: str) -> str:
    """Take a file out of the string literal GigaChat put it in. The shape is strict: the text
    inside starts with a literal backslash-n and has no real newline, so a file that only
    begins with a docstring never matches."""
    m = _WRAPPED_FILE.fullmatch(v)
    if not m:
        return v
    quote, body = m.groups()
    out = None
    if quote not in body:  # otherwise it would parse as several literals and lose the quotes
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")  # "\d" in a regex is only a warning
                out = ast.literal_eval(quote + body + quote)
            out.encode()  # half an emoji can't be written to a file
        except (SyntaxError, ValueError):
            pass
    if not isinstance(out, str):
        out = body.replace("\\n", "\n").replace("\\t", "\t")
    return out.removeprefix("\n")


_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "/": "/"}


def _unescape_once(v: str) -> str:
    """Undo one layer of JSON escaping, also when stray quotes make it invalid JSON."""
    try:
        out = json.loads(f'"{v}"')
        out.encode()  # half an emoji can't be written to a file
        return out
    except ValueError:
        return re.sub(r"\\(.)", lambda m: _ESCAPES.get(m[1], m[0]), v)


_FENCE = re.compile(r"\s*```[a-z]*(?:\n|\\+n)")


def _is_python(v: str) -> bool:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return bool(ast.parse(v).body)
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        return False


def _repair_python(sent: str) -> str | None:
    """Recover a Python file that arrived garbled: layers of escaping, code fences, the end of the
    model's own call. A repair counts only if the result is valid Python; otherwise None."""
    bases = [sent]
    body = _FENCE.sub("", sent, count=1) if _FENCE.match(sent) else sent
    cut = re.search(r"""(?:\n|\\+n)\s*```""", body)
    if cut:
        bases.append(body[: cut.start()])
    for m in re.finditer(r"""["']{1,3}\s*,?\s*(?:path\s*=[^\n]*)?\)?[\s`)]*$""", body[-200:]):
        bases.append(body[: len(body) - len(body[-200:]) + m.start()])
    for base in bases:
        v = base
        for _ in range(4):
            if _is_python(v) and v != sent:
                return v.strip("\n") + "\n"
            if "\\" not in v:
                break
            v = re.sub(r"\\(.)", lambda m: _ESCAPES.get(m[1], m[0]), v)
        # layers mixed within one file
        v = re.sub(r"\\+([\"'])", r"\1", re.sub(r"\\+n", "\n", base))
        if v != sent and _is_python(v):
            return v.strip("\n") + "\n"
    return None


def unescape_gigachat_args(args: dict[str, Any]) -> dict[str, Any]:
    """GigaChat-2-Max and -Pro often return multi-line strings escaped once too often: no real
    newlines, literal backslash-n instead, so a written file is one broken line. Decode such
    strings. File contents sometimes arrive escaped several times, so those are decoded until
    real lines appear. Strings that already contain a newline, or no backslash-n, are left alone,
    except file contents wrapped whole in a string literal (see _unwrap_file)."""

    def fix(k: str, v: Any) -> Any:
        if not isinstance(v, str) or "\\n" not in v:
            return v
        if k == "content" and (out := _unwrap_file(v)) != v:
            return out
        for _ in range(4 if k == "content" else 1):
            if "\n" in v or "\\n" not in v:
                break
            v = _unescape_once(v)
        return v

    fixed = {k: fix(k, v) for k, v in args.items()}
    sent, got = args.get("content"), fixed.get("content")
    if isinstance(sent, str) and str(args.get("path", "")).endswith(".py") and len(sent) < 200_000:
        if not _is_python(got) and (repaired := _repair_python(sent)):
            fixed["content"] = repaired
    return fixed


def price_table() -> dict[str, tuple[float, float]]:
    """Prices LiteLLM doesn't know, in USD per million tokens, from CAPSORYN_PRICES:
    {"provider/model": [input, output]}. They also let USD budgets limit those models."""
    raw = os.environ.get("CAPSORYN_PRICES")
    if not raw:
        return {}
    try:
        table = {k: (float(i), float(o)) for k, (i, o) in json.loads(raw).items()}
    except (ValueError, TypeError, AttributeError) as e:
        raise ModelError('CAPSORYN_PRICES must look like {"provider/model": [1.5, 6.0]}') from e
    if any(not 0 <= p < 1e6 for pair in table.values() for p in pair):
        raise ModelError("CAPSORYN_PRICES has a price that is negative or not a number")
    return table


def is_priced(name: str) -> bool:
    if name.startswith("fake") or sum(price_table().get(name, (0, 0))) > 0:
        return True
    try:
        import litellm

        return (litellm.get_model_info(name).get("input_cost_per_token") or 0) > 0
    except Exception:
        return False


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
        cap = int(os.environ.get("CAPSORYN_MAX_INPUT_TOKENS") or 0)
        if cap:  # a server can bound what one call may cost
            self.max_input_tokens = min(self.max_input_tokens, cap)
        self.price = price_table().get(name)

    def complete(self, transcript: list[dict], tools: list[dict]) -> ModelTurn:
        import litellm  # heavy import; only when a real model is used

        litellm.suppress_debug_info = True
        extra: dict[str, Any] = {}
        if is_gigachat(self.name):
            extra["ssl_verify"] = gigachat_ca()
            secure_gigachat_login(extra["ssl_verify"])
        t0 = time.monotonic()
        try:
            resp = litellm.completion(
                model=self.name,
                messages=to_openai_messages(transcript),
                tools=to_openai_tools(tools),
                tool_choice="auto",
                timeout=float(os.environ.get("CAPSORYN_MODEL_TIMEOUT") or DEFAULT_MODEL_TIMEOUT_S),
                **extra,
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
            if is_gigachat(self.name):
                args = unescape_gigachat_args(args)
            calls.append(ToolCall(id=c.id or f"call_{i}", name=c.function.name, arguments=args))
        usage = getattr(resp, "usage", None)
        try:
            cost = float(litellm.completion_cost(completion_response=resp) or 0.0)
        except Exception:
            cost = 0.0
        if self.price:
            cost = ((getattr(usage, "prompt_tokens", 0) or 0) * self.price[0]
                    + (getattr(usage, "completion_tokens", 0) or 0) * self.price[1]) / 1e6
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
