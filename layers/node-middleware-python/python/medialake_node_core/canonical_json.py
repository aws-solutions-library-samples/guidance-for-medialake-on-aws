"""Canonical JSON serialization + the replay digest identity set.

One canonical serializer, implemented **identically** in Python and
TypeScript (``layers/node-middleware-js/nodejs/node_middleware/canonical_json.ts``),
per the locked decision register:

1. Object keys sorted lexicographically at every depth — by **UTF-16 code
   unit** (JS default string sort), not code point, so both runtimes agree
   on astral-plane keys.
2. Arrays preserve order (order-insensitive fields are sorted by the
   *caller* before serialization).
3. ``None``-valued object keys are omitted (JS ``undefined``-drop analog);
   ``null`` inside arrays is preserved.
4. UTF-8 strings, escaped exactly like ``JSON.stringify`` (short escapes
   for ``\\b \\f \\n \\r \\t``, ``\\u00xx`` lowercase for other control
   chars, non-ASCII kept raw).
5. Canonical number form: the ECMAScript ``Number::toString`` algorithm,
   so ``1.5e16`` serializes as ``15000000000000000`` and ``1e-7`` as
   ``1e-7`` in both runtimes. Booleans stay booleans.
6. Output is minified (no whitespace).

**Conformance is a correctness boundary** — a byte divergence silently
breaks every replay key. Shared cross-runtime vectors live at
``contracts/replay/canonical-json-vectors.json`` and are asserted by both
runtimes' test suites (AR-P2-4).

The digest identity set is implemented on top:

- ``resolved_step_config_digest`` — resolved step config, ephemeral fields
  dropped.
- ``declared_input_set_digest`` — S3 artifacts via **verbatim** CRC64NVME
  checksums and inline ``text``/``json``/``any`` handle values via
  canonical-JSON SHA-256 (decision A).
- ``step_digest`` and the composite ``step_replay_key``.

All digests are written ``sha256:<hex>``. Content checksums are read
**verbatim from the Asset Component** — never recomputed, never
re-encoded — so derived ``CRC64NVME:{value}`` keys equal the Asset GSI1
``HASH#`` form by construction. An input lacking a stored checksum marks
the step **non-reusable**.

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
    "checksum_key",
    "declared_input_set_digest",
    "drop_ephemeral",
    "normalize_inline_input",
    "normalize_s3_input",
    "read_checksum_verbatim",
    "resolved_step_config_digest",
    "sha256_digest",
    "step_digest",
    "step_replay_key",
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


# ---------------------------------------------------------------------------
# Canonical serializer
# ---------------------------------------------------------------------------


def _format_number(value: float) -> str:
    """ECMAScript ``Number::toString(10)`` for a finite double.

    Mirrors JS ``String(n)`` so both runtimes emit identical bytes:
    integral values < 1e21 render without a decimal point or exponent;
    the exponential form kicks in at >= 1e21 and < 1e-6.
    """
    if isinstance(value, bool):  # defensive; bools handled by caller
        raise TypeError("bool is not a number here")
    if math.isnan(value) or math.isinf(value):
        msg = "NaN/Infinity are not valid canonical JSON numbers"
        raise ValueError(msg)
    if isinstance(value, int):
        return str(value)
    if value == 0:
        return "0"  # JS String(-0) === "0"

    negative = value < 0
    # Shortest round-trip digits (Python repr == shortest, same as JS).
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
    # n: value == 0.<digits> * 10**n  (spec's s*10^(n-k) with k=len(digits))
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
    """Escape exactly like ``JSON.stringify`` (raw UTF-8, lowercase \\u00xx)."""
    return json.dumps(value, ensure_ascii=False)


def _utf16_sort_key(key: str) -> bytes:
    """UTF-16 code-unit sort key — matches the JS default string sort."""
    return key.encode("utf-16-be", errors="surrogatepass")


def canonical_json(value: Any) -> str:
    """Serialize ``value`` to canonical JSON (minified).

    Raises:
        TypeError: for non-JSON types (set, bytes, custom objects) and
            non-string dict keys — canonical input must already be plain
            JSON data; silent coercion would fork the two runtimes.
        ValueError: for NaN/Infinity.
    """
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


# ---------------------------------------------------------------------------
# Digest identity set
# ---------------------------------------------------------------------------


def sha256_digest(value: Any) -> str:
    """``sha256:<hex>`` over the canonical JSON encoding of ``value``."""
    encoded = canonical_json(value).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def resolved_step_config_digest(resolved_config: dict[str, Any]) -> str:
    """Digest of the fully-resolved step config, ephemeral fields dropped."""
    return sha256_digest(drop_ephemeral(resolved_config))


def read_checksum_verbatim(component: dict[str, Any]) -> dict[str, str] | None:
    """Read a CRC64NVME checksum **verbatim** off an Asset Component.

    Returns the ``{"algorithm": "CRC64NVME", "value": "<value>"}`` object,
    or ``None`` when the component carries no stored checksum — in which
    case the step run is **non-reusable**. The value is never
    recomputed or re-encoded.
    """
    checksum = component.get("checksum")
    if isinstance(checksum, dict):
        value = checksum.get("value")
        algorithm = checksum.get("algorithm") or "CRC64NVME"
        if value:
            return {"algorithm": str(algorithm), "value": str(value)}
    # Flat form some component projections use.
    value = component.get("checksum_value") or component.get("checksumValue")
    if value:
        return {"algorithm": "CRC64NVME", "value": str(value)}
    return None


def checksum_key(checksum: dict[str, str]) -> str:
    """Derive the ``CRC64NVME:{value}`` key — equals the Asset GSI1 ``HASH#`` form."""
    return f"{checksum['algorithm']}:{checksum['value']}"


def normalize_s3_input(
    *,
    role: str,
    s3_uri: str,
    checksum: dict[str, str],
    content_type: str = "",
) -> dict[str, Any]:
    """Normalize an essence/S3 artifact input (decision A)."""
    return {
        "role": role,
        "s3Uri": s3_uri,
        "checksum": {"algorithm": checksum["algorithm"], "value": checksum["value"]},
        "contentType": content_type,
    }


def normalize_inline_input(*, role: str, value: Any) -> dict[str, Any]:
    """Normalize an inline control-flow input (``text``/``json``/``any`` handles)."""
    return {"role": role, "kind": "inline", "valueDigest": sha256_digest(value)}


def declared_input_set_digest(normalized_inputs: list[dict[str, Any]]) -> str:
    """Digest over the declared input set, sorted by role (decision A)."""
    ordered = sorted(normalized_inputs, key=lambda i: _utf16_sort_key(str(i.get("role", ""))))
    return sha256_digest(ordered)


def step_digest(
    *,
    step_name: str,
    node_id: str,
    node_version: str,
    runtime: str,
    handler_identity: str,
    code_package_digest: str,
    replay_schema_version: str = "1",
    output_contract_version: str = "1",
) -> str:
    """The authoritative step identity digest (includes code digest)."""
    return sha256_digest(
        {
            "stepName": step_name,
            "nodeId": node_id,
            "nodeVersion": node_version,
            "runtime": runtime,
            "handlerIdentity": handler_identity,
            "codePackageDigest": code_package_digest,
            "replaySchemaVersion": replay_schema_version,
            "outputContractVersion": output_contract_version,
        }
    )


def step_replay_key(
    *,
    tenant_id: str,
    environment_id: str,
    asset_id: str,
    asset_checksum: str,
    pipeline_digest: str,
    step_name: str,
    step_digest: str,
    resolved_step_config_digest: str,
    declared_input_set_digest: str,
    allow_reuse: bool,
) -> str:
    """The composite, asset-centric step replay key (decision 1)."""
    return sha256_digest(
        {
            "tenantId": tenant_id,
            "environmentId": environment_id,
            "assetId": asset_id,
            "assetChecksum": asset_checksum,
            "pipelineDigest": pipeline_digest,
            "stepName": step_name,
            "stepDigest": step_digest,
            "resolvedStepConfigDigest": resolved_step_config_digest,
            "declaredInputSetDigest": declared_input_set_digest,
            "allowReuse": allow_reuse,
        }
    )
