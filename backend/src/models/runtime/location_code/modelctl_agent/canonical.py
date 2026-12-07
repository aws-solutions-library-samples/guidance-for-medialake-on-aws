"""RFC 8785 (JCS) canonical JSON for signed status.

The agent ships without the home runtime, so this is a standard-library copy of
``models.runtime.state.status_envelope.canonical_json``. A test holds the two byte-equal on every
envelope shape the agent emits; home verifies over its own copy, so any drift fails verification
rather than passing silently.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from typing import Any


def _canon(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            return str(int(value))
        raise ValueError("status envelopes carry integers only, not floats")
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, Mapping):
        keys = sorted(value, key=lambda k: str(k).encode("utf-16-be"))
        return (
            "{"
            + ",".join(f"{json.dumps(str(k), ensure_ascii=False)}:{_canon(value[k])}" for k in keys)
            + "}"
        )
    if isinstance(value, list | tuple):
        return "[" + ",".join(_canon(v) for v in value) + "]"
    raise ValueError(f"cannot canonicalize {type(value).__name__}")


def canonical_json(value: Any) -> bytes:
    return _canon(value).encode("utf-8")


def envelope_digest(wire: Mapping[str, Any]) -> bytes:
    return hashlib.sha256(canonical_json(wire)).digest()


def fingerprint(public_key_der: bytes) -> str:
    return "sha256:" + hashlib.sha256(public_key_der).hexdigest()
