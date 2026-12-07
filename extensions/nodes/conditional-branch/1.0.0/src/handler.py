"""Conditional-branch pipeline node handler (1.0.0).

Evaluates an ordered list of branch rules against ``inputs.data`` and routes
the payload to the first matching output handle.  If no branch matches the
fallthrough output ``default`` is used.

Routing key convention (CB-5 / CB-7):
    - Matching branch: ``branch_{rule.id}``   e.g. ``branch_my-check``
    - No match:        ``default``

Operator table (exactly 13 operators, per CB-4 spec).  This docstring is the
**canonical semantic reference for CB-8's TypeScript conformance mirror** — any
TS implementation MUST match these semantics byte-for-byte:

``eq`` / ``ne``
    Equality / inequality after coercion.  Both the resolved field value and
    the configured ``value`` are coerced to the type declared by
    ``value_type`` (``"string"`` → ``str``, ``"number"`` → ``float``,
    ``"boolean"`` → ``bool``).  When ``value_type`` is absent both sides are
    compared as-is (Python equality).

``gt`` / ``gte`` / ``lt`` / ``lte``
    Numeric comparison.  Both sides are coerced to ``float``.  If either
    side cannot be converted to float the branch is treated as *no match*
    (never raises).

``exists``
    The resolved field value is not ``None`` (i.e. the dot-path is present
    and the value is not ``None``).

``notExists``
    The resolved field value is ``None`` (i.e. the dot-path is absent or
    the field's value is ``None``).

``contains``
    If the field is a ``str``: ``str(value) in field``.
    If the field is a ``list``: ``value in field`` (membership).
    Otherwise: no match.

``startsWith``
    ``str(field).startswith(str(value))``.

``endsWith``
    ``str(field).endswith(str(value))``.

``in``
    ``value`` must be a list.  The field value (after coercion) is checked
    for membership: ``field_coerced in value``.  If ``value`` is not a
    list the branch is treated as no match.

``regex``
    ``re.search(value, str(field))``.

    **ReDoS guard** — two defences are applied:
    1. **Input-length cap**: if ``len(str(field)) > 10000`` the branch is
       skipped immediately (returns no-match).  This bounds worst-case
       backtracking without requiring a thread/subprocess.
    2. **Compile-time guard**: a non-compiling pattern is caught at
       evaluation time and treated as no match (validation at deploy time
       already rejects bad patterns, but we are defensive at runtime).

    Any exception during regex evaluation → no match, never crash.

Error policy
    Any exception raised while evaluating a branch operator is caught,
    logged at DEBUG level, and treated as *no match* for that branch.
    Evaluation continues with the next branch.  The evaluator never
    propagates operator errors to the caller.
"""

from __future__ import annotations

import re
from typing import Any

try:
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler
except ImportError:  # pragma: no cover — only hits when running outside Lambda
    import sys
    from pathlib import Path

    _LAYER_ROOT = (
        Path(__file__).resolve().parents[4]
        / "layers"
        / "node-middleware-python"
        / "python"
    )
    sys.path.insert(0, str(_LAYER_ROOT))
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = ["handler"]

# Maximum input string length before the regex operator short-circuits.
_REGEX_MAX_INPUT_LEN: int = 10_000


# ---------------------------------------------------------------------------
# Dot-path resolver (shared utility for walking dot-notation paths on dicts)
# ---------------------------------------------------------------------------


def _resolve_path(data: dict[str, Any], path: str) -> Any:
    """Walk ``path`` segments on ``data`` — return ``None`` if missing.

    Supports dict keys and list indices. A numeric segment indexes into a
    list (``video.0.format`` → first video track's format); negative indices
    count from the end (``video.-1``). Out-of-range or non-numeric segments on
    a list, and any segment on a scalar, short-circuit to ``None`` (so ``a.b``
    on ``{"a": 1}`` returns ``None`` rather than raising).
    """
    current: Any = data
    for segment in path.split("."):
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        elif isinstance(current, list):
            try:
                idx = int(segment)
            except (ValueError, TypeError):
                return None
            if -len(current) <= idx < len(current):
                current = current[idx]
            else:
                return None
        else:
            return None
    return current


# ---------------------------------------------------------------------------
# Type coercion helpers
# ---------------------------------------------------------------------------


def _coerce(value: Any, value_type: str | None) -> Any:
    """Coerce ``value`` to the type indicated by ``value_type``.

    Returns the coerced value, or raises ``ValueError`` / ``TypeError`` if
    the conversion fails — callers must catch and treat as no-match.

    - ``"number"``  → ``float(value)``
    - ``"boolean"`` → ``bool(value)`` after normalising string literals
      ``"true"``/``"false"`` (case-insensitive).
    - ``"string"``  → ``str(value)``
    - ``None``      → identity (no coercion).
    """
    if value_type == "number":
        return float(value)
    if value_type == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            s = value.strip().lower()
            if s == "true":
                return True
            if s == "false":
                return False
            raise ValueError(f"Cannot coerce {value!r} to boolean")
        return bool(value)
    if value_type == "string":
        return str(value)
    # No coercion — return as-is.
    return value


# ---------------------------------------------------------------------------
# Canonical operator table
# ---------------------------------------------------------------------------


def _apply_operator(
    field_value: Any,
    operator: str,
    rule_value: Any,
    value_type: str | None,
) -> bool:
    """Apply a single operator and return True on match.

    All exceptions are allowed to propagate — the caller wraps in try/except.
    See module docstring for full operator semantics (CB-8 reference).
    """
    if operator == "exists":
        return field_value is not None

    if operator == "notExists":
        return field_value is None

    if operator == "regex":
        s = str(field_value)
        if len(s) > _REGEX_MAX_INPUT_LEN:
            return False
        try:
            pattern = re.compile(rule_value)
        except re.error:
            return False
        return bool(pattern.search(s))

    if operator == "contains":
        if isinstance(field_value, str):
            return str(rule_value) in field_value
        if isinstance(field_value, list):
            return rule_value in field_value
        return False

    if operator == "startsWith":
        return str(field_value).startswith(str(rule_value))

    if operator == "endsWith":
        return str(field_value).endswith(str(rule_value))

    if operator == "in":
        if not isinstance(rule_value, list):
            return False
        coerced_field = _coerce(field_value, value_type)
        return coerced_field in rule_value

    # eq / ne / gt / gte / lt / lte — coerce both sides
    coerced_field = _coerce(field_value, value_type)
    coerced_rule = _coerce(rule_value, value_type)

    if operator == "eq":
        return coerced_field == coerced_rule
    if operator == "ne":
        return coerced_field != coerced_rule

    # Numeric comparison — force float conversion here even if value_type
    # wasn't "number" (gt/gte/lt/lte are numeric-only per spec).
    f_float = float(coerced_field)  # type: ignore[arg-type]
    r_float = float(coerced_rule)  # type: ignore[arg-type]

    if operator == "gt":
        return f_float > r_float
    if operator == "gte":
        return f_float >= r_float
    if operator == "lt":
        return f_float < r_float
    if operator == "lte":
        return f_float <= r_float

    # Unknown operator — no match.
    return False


# ---------------------------------------------------------------------------
# Node handler
# ---------------------------------------------------------------------------


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Route the incoming payload to the first matching branch output.

    Reads ``ctx.config["branches"]`` (list of branch rules).  For each branch
    in order:
    1. Resolves ``branch["field"]`` as a dot-path on ``inputs.data``.
    2. Applies the operator via :func:`_apply_operator`.
    3. On first match returns ``routing_key = "branch_" + branch["id"]``.

    If no branch matches, returns ``routing_key = "default"``.

    The original ``inputs.data`` is passed through verbatim as
    ``NodeOutput.data`` so downstream nodes receive full context.

    Args:
        ctx: Node execution context with ``config.branches``.
        inputs: Upstream payload; ``inputs.data`` is evaluated.

    Returns:
        :class:`NodeOutput` with:

        - ``data`` — the original ``inputs.data`` passed through unchanged.
        - ``routing_key`` — ``"branch_{id}"`` on first match, ``"default"``
          otherwise.  Surfaced by the middleware as ``routed_to`` in the SFN
          slim response.
    """
    log = ctx.logger
    branches = ctx.config.get("branches") or []
    # Preserve the upstream payload verbatim for output (per the contract
    # above).  Only use a dict-only fallback for dot-path resolution, which
    # requires a mapping — coercing a falsey-but-valid payload to ``{}`` here
    # would change ``NodeOutput.data``.
    output_data = inputs.data
    lookup_data = output_data if isinstance(output_data, dict) else {}

    routing_key = "default"

    for branch in branches:
        branch_id = branch.get("id", "")
        field_path = branch.get("field", "")
        operator = branch.get("operator", "")
        rule_value = branch.get("value")
        value_type = branch.get("value_type")

        field_value = _resolve_path(lookup_data, field_path) if field_path else None

        try:
            matched = _apply_operator(field_value, operator, rule_value, value_type)
        except Exception as exc:  # noqa: BLE001 — operator errors are never fatal
            log.debug(
                "conditional-branch: operator error treated as no-match",
                extra={
                    "branch_id": branch_id,
                    "operator": operator,
                    "error": str(exc),
                },
            )
            matched = False

        if matched:
            routing_key = f"branch_{branch_id}"
            break

    log.info(
        "conditional-branch: routing",
        extra={
            "routing_key": routing_key,
            "branches_evaluated": len(branches),
        },
    )

    return NodeOutput(data=output_data, routing_key=routing_key)
