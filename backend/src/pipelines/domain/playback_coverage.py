"""Playback coverage computation — pure rules.

Coverage answers one question per execution: *is the canonical event history
complete enough to trust Playback for this run?* Computed from three durable
inputs — the state document, the projected event documents, and the canonical
step rows — and written back as the reconciler-owned ``playback`` object.

Verification is per expected OWNERSHIP:

* ``workflow_eventbridge`` — the lifecycle processor owns ``execution.started``
  and the terminal ``execution.*`` event; a terminal state document without
  them is a delivery gap, not an SFN-chain break.
* ``sfn_history`` — the SFN ingest owns ``step.*``; every terminal step row's
  advancing observation (its persisted ``source_event_id`` ordering evidence) is
  expected as a projected event per ``(execution_id, redrive_epoch, source)``.
  The subscription filter drops unmapped types BY DESIGN, so the check is
  evidence-based (rows attest to what was observed), never a naive
  every-sequence-number chain.

Coverage values: ``complete`` (nothing missing), ``partial`` (events exist but
gaps remain), ``none`` (no events at all). Any post-deployment execution
without coverage is an alarmed defect — never a "pre-journal execution" UX.
"""

from __future__ import annotations

from typing import Any

__all__ = ["TERMINAL_EXECUTION_EVENTS", "compute_coverage"]

#: Terminal execution.* families ↔ the projection status that implies them.
TERMINAL_EXECUTION_EVENTS: dict[str, str] = {
    "succeeded": "execution.completed",
    "cached": "execution.completed",
    "failed": "execution.failed",
    "timed_out": "execution.timed_out",
    "aborted": "execution.aborted",
}

_TERMINAL_STEP_STATUSES = frozenset({"succeeded", "failed", "timed_out", "aborted"})


def compute_coverage(
    *,
    status: str,
    end_time: str | None,
    events: list[dict[str, Any]],
    step_rows: list[dict[str, Any]],
    verified_at: str,
) -> dict[str, Any]:
    """Compute the ``playback`` coverage object for one execution.

    Args:
        status: The projection-level execution status.
        end_time: The execution's terminal moment (ISO), when terminal.
        events: Projected event documents for this execution (any order).
        step_rows: Canonical step rows as dicts (``step_name`` / ``attempt`` /
            ``status`` / ``source_event_id``).
        verified_at: The verification moment (caller's clock, ISO).
    """
    missing_sources: set[str] = set()
    missing_count = 0

    event_types = {str(e.get("event_type", "")) for e in events}

    # EventBridge lifecycle ownership — validated from expected ownership,
    # never forced into the SFN predecessor chain.
    if "execution.started" not in event_types:
        missing_count += 1
        missing_sources.add("workflow_eventbridge")
    expected_terminal = TERMINAL_EXECUTION_EVENTS.get(status)
    if expected_terminal and expected_terminal not in event_types:
        missing_count += 1
        missing_sources.add("workflow_eventbridge")

    # SFN history ownership — per (execution, redrive_epoch, source): each
    # terminal step row's persisted advancing observation must be projected.
    projected_sfn_ids = {
        (int(e.get("redrive_epoch", 0) or 0), str(e.get("source_identity", "")))
        for e in events
        if e.get("source") == "sfn_history"
    }
    for row in step_rows:
        if str(row.get("status", "")) not in _TERMINAL_STEP_STATUSES:
            continue
        source_event_id = row.get("source_event_id")
        if not source_event_id:
            # A pre-evidence row (no ordering ids persisted) cannot be
            # chain-verified — count it as a gap so it is visible, not hidden.
            missing_count += 1
            missing_sources.add("sfn_history")
            continue
        key = (int(row.get("attempt", 0) or 0), str(source_event_id))
        if key not in projected_sfn_ids:
            missing_count += 1
            missing_sources.add("sfn_history")

    if not events:
        coverage = "none"
    elif missing_count == 0:
        coverage = "complete"
    else:
        coverage = "partial"

    if coverage == "complete" and end_time:
        verified_through_at = end_time
    else:
        timestamps = sorted(str(e.get("@timestamp", "")) for e in events if e.get("@timestamp"))
        verified_through_at = timestamps[-1] if timestamps else verified_at

    return {
        "coverage": coverage,
        "verified_at": verified_at,
        "verified_through_at": verified_through_at,
        "missing_event_count": missing_count,
        "missing_sources": sorted(missing_sources),
        # Policy-derived; the current policy is uniform (execution-scoped S3
        # payloads exist within the hot window for every run).
        "payload_inspection": "expected_available",
    }
