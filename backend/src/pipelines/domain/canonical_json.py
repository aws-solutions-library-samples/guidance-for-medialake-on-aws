"""Canonical JSON serializer — vendored twin for the pipelines service.

This is a **byte-identical vendored copy** of
``layers/node-middleware-python/python/medialake_node_core/canonical_json.py``
(the replay serializer). The pipelines service
Lambdas (invalidation API) do not bundle the
node-middleware layer, yet MUST produce the exact same replay-key bytes the
middleware writes — a divergence silently breaks every replay pointer.

Parity is enforced by the shared cross-runtime conformance vectors at
``contracts/replay/canonical-json-vectors.json``: this module, the layer
module, and the TypeScript twin are all asserted against the same file
(AR-P2-4). If you change one implementation, regenerate the vectors and
every suite will tell you whether the others still agree.

Rules: keys sorted lexicographically (UTF-16 code
units) at every depth; arrays preserve order; ``None`` object values
omitted (``null`` in arrays preserved); raw UTF-8 strings with
``JSON.stringify`` escaping; ECMAScript ``Number::toString`` number form;
minified output. All digests are ``sha256:<hex>``.

Pure module — no AWS imports, no I/O.

"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any

__all__ = [
    "EPHEMERAL_FIELDS",
    "canonical_json",
    "drop_ephemeral",
    "sha256_digest",
]

# Ephemeral fields dropped before hashing (camelCase + snake_case).
EPHEMERAL_FIELDS: frozenset[str] = frozenset(
    {
        "requestId",
        "request_id",
        "traceId",
        "trace_id",
        "debugRunId",
        "debug_run_id",
        "retryCount",
        "retry_count",
        "retry_attempt",
        "retryAttempt",
        "lambdaRequestId",
        "lambda_request_id",
        "xrayTraceId",
        "xray_trace_id",
        "correlationId",
        "correlation_id",
        "executionId",
        "execution_id",
        "executionPrefix",
        "execution_prefix",
        "pathPrefix",
        "path_prefix",
    }
)


def _format_number(value: float) -> str:
    """ECMAScript ``Number::toString(10)`` for a finite double."""
    if math.isnan(value) or math.isinf(value):
        msg = "NaN/Infinity are not valid canonical JSON numbers"
        raise ValueError(msg)
    if isinstance(value, int):
        return str(value)
    if value == 0:
        return "0"  # JS String(-0) === "0"

    negative = value < 0
    s = repr(abs(value))
    if "e" in s:
        mantissa, _, exp_str = s.partition("e")
        exp10 = int(exp_str)
    else:
        mantissa, exp10 = s, 0
    if "." in mantissa:
        int_part, frac_part = mantissa.split(".")
    else:
        int_part, frac_part = mantissa, ""
    raw_digits = (int_part + frac_part).lstrip("0")
    digits = raw_digits.rstrip("0")
    leading_zeros = len(int_part + frac_part) - len(raw_digits)
    n = len(int_part) - leading_zeros + exp10
    k = len(digits)

    if k <= n <= 21:
        out = digits + "0" * (n - k)
    elif 0 < n <= 21:
        out = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        out = "0." + "0" * (-n) + digits
    elif k == 1:
        out = f"{digits}e{'+' if n - 1 >= 0 else '-'}{abs(n - 1)}"
    else:
        out = f"{digits[0]}.{digits[1:]}e{'+' if n - 1 >= 0 else '-'}{abs(n - 1)}"
    return "-" + out if negative else out


def _format_string(value: str) -> str:
    """Escape exactly like ``JSON.stringify`` (raw UTF-8)."""
    return json.dumps(value, ensure_ascii=False)


def _utf16_sort_key(key: str) -> bytes:
    """UTF-16 code-unit sort key — matches the JS default string sort."""
    return key.encode("utf-16-be", errors="surrogatepass")


def canonical_json(value: Any) -> str:
    """Serialize ``value`` to canonical JSON (the replay serializer's rules, minified)."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return _format_number(value)
    if isinstance(value, str):
        return _format_string(value)
    if isinstance(value, list | tuple):
        return "[" + ",".join("null" if v is None else canonical_json(v) for v in value) + "]"
    if isinstance(value, dict):
        for key in value:
            if not isinstance(key, str):
                msg = f"Canonical JSON object keys must be strings, got {type(key).__name__}"
                raise TypeError(msg)
        parts: list[str] = []
        for key in sorted(value.keys(), key=_utf16_sort_key):
            item = value[key]
            if item is None:
                continue  # rule 3 — null keys omitted
            parts.append(_format_string(key) + ":" + canonical_json(item))
        return "{" + ",".join(parts) + "}"
    msg = f"Type {type(value).__name__} is not canonical-JSON serializable"
    raise TypeError(msg)


def drop_ephemeral(value: Any, extra_fields: frozenset[str] | set[str] | None = None) -> Any:
    """Recursively drop ephemeral fields from dicts before hashing."""
    fields = EPHEMERAL_FIELDS if extra_fields is None else EPHEMERAL_FIELDS | set(extra_fields)
    if isinstance(value, dict):
        return {k: drop_ephemeral(v, extra_fields) for k, v in value.items() if k not in fields}
    if isinstance(value, list | tuple):
        return [drop_ephemeral(v, extra_fields) for v in value]
    return value


def sha256_digest(value: Any) -> str:
    """``sha256:<hex>`` over the canonical JSON encoding of ``value``."""
    encoded = canonical_json(value).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()
