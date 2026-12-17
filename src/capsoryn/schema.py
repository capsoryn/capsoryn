"""JSON Schema validation against the bundled capsule-spec schemas."""

from __future__ import annotations

import json
from functools import cache
from importlib import resources

from jsonschema import Draft202012Validator, FormatChecker

KINDS = ("manifest", "task", "event", "message", "checkpoint")


@cache
def validator(kind: str) -> Draft202012Validator:
    text = resources.files("capsoryn.schemas").joinpath(f"{kind}.schema.json").read_text()
    return Draft202012Validator(json.loads(text), format_checker=FormatChecker())


def errors(kind: str, obj: object) -> list[str]:
    return [
        f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
        for e in validator(kind).iter_errors(obj)
    ]
