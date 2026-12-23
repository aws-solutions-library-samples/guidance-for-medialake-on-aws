"""Usage-aggregate logic — derive rollup deltas from a stream execution record.

Reads only raw ``EXEC#`` records, excludes ``source == "test"`` (test and playground
runs never enter usage) and emits the per-record delta + the rollup day.

"""

from __future__ import annotations

from typing import Any


def execution_to_delta(item: dict[str, Any]) -> tuple[str, str, str, dict[str, Any]] | None:
    """Return ``(tenant_id, prompt_id, day, deltas)`` for a raw execution, or ``None``.

    Returns ``None`` for non-``EXEC#`` records and for ``test`` executions.
    """
    sk = str(item.get("SK", ""))
    if not sk.startswith("EXEC#"):
        return None
    if item.get("source") == "test":
        return None

    tenant_id = item.get("tenant_id")
    prompt_id = item.get("prompt_id")
    executed_at = str(item.get("executed_at") or "")
    if not tenant_id or not prompt_id or not executed_at:
        return None

    day = executed_at[:10]  # YYYY-MM-DD
    usage = item.get("usage") or {}
    status = item.get("status", "success")
    deltas = {
        "version": item.get("prompt_version") or item.get("version") or "draft",
        "source": item.get("source", "unknown"),
        "success": 1 if status == "success" else 0,
        "failure": 0 if status == "success" else 1,
        "prompt_tokens": _as_int(usage.get("prompt_tokens")),
        "completion_tokens": _as_int(usage.get("completion_tokens")),
        "total_tokens": _as_int(usage.get("total_tokens")),
        "latency_ms": _as_int(item.get("latency_ms")),
    }
    return tenant_id, prompt_id, day, deltas


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
