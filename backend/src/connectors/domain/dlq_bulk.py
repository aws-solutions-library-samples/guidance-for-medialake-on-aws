"""DLQ / Human-Review bulk + filter logic at scale — pure, no I/O.

The review experience must work for a handful or thousands of items: an operator filters
(by connector / error-code / classification / origin / status / time) and can
**select-all-matching-a-filter** — evaluated server-side, not just the loaded page — then bulk
replay or discard-with-reason, with a pre-flight eligibility count and per-item results.

This module owns the pure parts: filter matching, the bounded bulk cap (rate-limit), and result
summarization. The repository does the DynamoDB paging; the route orchestrates + gates on the
circuit breaker.
"""

from __future__ import annotations

from typing import Any

# Bounded bulk size so recovering a large DLQ stays responsive + rate-limited (provisional cap).
MAX_BULK_ITEMS = 500

# Camel-cased filter keys (wire) → stored Human-Review item attribute names.
_FILTER_FIELDS: dict[str, str] = {
    "status": "status",
    "retryability": "retryability",
    "errorCode": "error_code",
    "origin": "origin",
    "failureClass": "failure_class",
    "connectorId": "connector_id",
}


def normalize_filter(raw: dict[str, Any] | None) -> dict[str, str]:
    """Keep only recognized filter keys with non-empty values (drops unknowns / None)."""
    if not raw:
        return {}
    return {k: str(v) for k, v in raw.items() if k in _FILTER_FIELDS and v not in (None, "")}


def matches_filter(item: dict[str, Any], filt: dict[str, str] | None) -> bool:
    """True if a stored Human-Review item matches every clause of ``filt`` (AND semantics).

    An optional ``sinceIso`` clause (not in ``_FILTER_FIELDS``) is handled by the caller; this
    matches the equality clauses on the stored attributes.
    """
    for key, value in (filt or {}).items():
        field = _FILTER_FIELDS.get(key)
        if field is None:
            continue
        if str(item.get(field, "")) != str(value):
            return False
    return True


def within_time_window(item: dict[str, Any], since_iso: str | None) -> bool:
    """True if the item was last seen at/after ``since_iso`` (open-ended when absent)."""
    if not since_iso:
        return True
    seen = item.get("last_seen_at") or item.get("first_seen_at") or ""
    return str(seen) >= since_iso


def summarize_results(results: list[dict[str, Any]]) -> dict[str, int]:
    """Aggregate per-item bulk outcomes into {total, replayed, discarded, failed, skipped}."""
    summary = {"total": len(results), "replayed": 0, "discarded": 0, "failed": 0, "skipped": 0}
    for r in results:
        outcome = r.get("outcome")
        if outcome in summary:
            summary[outcome] += 1
    return summary
