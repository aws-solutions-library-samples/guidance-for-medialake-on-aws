"""Worker invocation stream — pure parsing, sort, and filter.

The Debug Console shows a connector's recent Worker invocations (bounded window) with outcome,
origin, error class, and duration — failure-first, filterable, object-key searchable. The
CloudWatch Logs Insights I/O lives in the gateway; this module owns the pure shaping so it is
fully unit-tested.
"""

from __future__ import annotations

from typing import Any

from domain.trace import OutcomeGroup
from shared_utilities.error_taxonomy import classify

# Outcomes considered a failure — sorted first (failure-first triage).
_FAILURE_OUTCOMES = frozenset({OutcomeGroup.FAILED.value})


def parse_invocation_row(row: dict[str, str]) -> dict[str, Any]:
    """Shape one Logs-Insights result row (a ``{field: value}`` map) into an invocation entry."""
    outcome = row.get("invocation_outcome") or "pending"
    error_code = row.get("invocation_error_code") or None
    duration_ms = row.get("invocation_duration_ms")
    try:
        duration = float(duration_ms) if duration_ms not in (None, "") else None
    except (ValueError, TypeError):
        duration = None
    classification = classify(error_code) if error_code else None
    return {
        "timestamp": row.get("@timestamp", ""),
        "objectKey": row.get("invocation_object_key", ""),
        "origin": row.get("invocation_origin") or "realtime",
        "outcome": outcome,
        "errorCode": error_code,
        "errorClass": (classification.failure_class.value if classification else None),
        "retryability": (classification.retryability.value if classification else None),
        "durationMs": duration,
    }


def _is_failure(entry: dict[str, Any]) -> bool:
    return entry.get("outcome") in _FAILURE_OUTCOMES or bool(entry.get("errorCode"))


def filter_invocations(
    invocations: list[dict[str, Any]],
    *,
    outcome: str | None = None,
    origin: str | None = None,
    error_class: str | None = None,
    object_key_search: str | None = None,
) -> list[dict[str, Any]]:
    """Apply the Debug Console filters (outcome / origin / error-class / object-key search)."""
    result = invocations
    if outcome:
        result = [i for i in result if i.get("outcome") == outcome]
    if origin:
        result = [i for i in result if i.get("origin") == origin]
    if error_class:
        result = [i for i in result if i.get("errorClass") == error_class]
    if object_key_search:
        needle = object_key_search.lower()
        result = [i for i in result if needle in str(i.get("objectKey", "")).lower()]
    return result


def sort_failure_first(invocations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Failures first, then by newest timestamp — the triage-oriented default order."""
    return sorted(
        invocations,
        key=lambda i: (0 if _is_failure(i) else 1, _neg_ts(i.get("timestamp", ""))),
    )


def _neg_ts(ts: str) -> str:
    # Descending timestamp within each failure group: invert the string for a stable sort key.
    return "".join(chr(255 - ord(c)) if ord(c) < 255 else c for c in ts)


def shape_invocations(
    rows: list[dict[str, str]],
    *,
    outcome: str | None = None,
    origin: str | None = None,
    error_class: str | None = None,
    object_key_search: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Parse → filter → failure-first sort → bound. The whole pure pipeline."""
    parsed = [parse_invocation_row(r) for r in rows]
    filtered = filter_invocations(
        parsed,
        outcome=outcome,
        origin=origin,
        error_class=error_class,
        object_key_search=object_key_search,
    )
    return sort_failure_first(filtered)[:limit]
