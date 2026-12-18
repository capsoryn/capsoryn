"""Scrub credentials from text before it is written into a capsule."""

from __future__ import annotations

import os
import re

KEY_ENV_HINTS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")
PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"AIza[0-9A-Za-z_\-]{30,}"),
    re.compile(r"\b0x[0-9a-fA-F]{64}\b"),  # EVM private key shape
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{16,}"),
    re.compile(r"(?i)(basic\s+)[A-Za-z0-9+/=]{20,}"),  # HTTP basic auth, e.g. GigaChat credentials
]


def redact(text: str) -> str:
    for name, value in os.environ.items():
        if value and len(value) >= 12 and any(h in name.upper() for h in KEY_ENV_HINTS):
            text = text.replace(value, f"[redacted:{name}]")
    for p in PATTERNS:
        text = p.sub(lambda m: (m.group(1) if m.groups() else "") + "[redacted]", text)
    return text
