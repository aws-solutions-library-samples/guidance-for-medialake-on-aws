"""Which step row a ``StepFailureHandled`` event is about (pure).

A tolerated failure (``on_failure: continue``, or a failure route) publishes
``StepFailureHandled`` from the state machine (``contracts/events/
step-failure-handled.schema.json``). The step's row is already FAILED — the SFN
history ingest saw the Task fail — and nothing on it says the run went on. The
step-failure-handled worker finds that row with :func:`pick_handled_step` and
stamps ``failure_handled`` on it, so the run view can say "failed, and the
pipeline continued" instead of showing a failed step in a succeeded run.
"""

from __future__ import annotations

from typing import Any

from domain.models import NodeStatus, StepExecution

__all__ = [
    "HANDLED_STATUSES",
    "failure_handled_marker",
    "needs_status_correction",
    "pick_handled_step",
]

#: The row statuses a handled failure can have (a Task that timed out is caught too).
HANDLED_STATUSES = frozenset({NodeStatus.FAILED, NodeStatus.TIMED_OUT})

#: Longest ``cause`` kept on the row; the full one is in the run's history.
_MAX_CAUSE = 2000


def pick_handled_step(
    steps: list[StepExecution], *, step: str, node_instance_id: str
) -> StepExecution | None:
    """The step's newest terminal attempt, or ``None`` if it is not recorded yet.

    A step's state is named by its alias, or by its instance id when two aliases
    collide, and the I/O ingest may also have stamped ``node_instance_id``; any
    of the three identifies it. ``None`` means the ingest has not written a
    terminal row yet, so the caller retries.

    A ``succeeded`` row is accepted too. In the vended Step Functions logs a
    ``TaskFailed`` entry carries no state name, so the log ingest cannot attribute
    it, and the ``TaskStateExited`` that follows a CAUGHT failure records the step
    as succeeded (seen live in a dev account). The ``StepFailureHandled`` event
    is the proof that it failed; :func:`needs_status_correction` says so.
    """
    names = {step, node_instance_id}
    candidates = [
        s
        for s in steps
        if s.status in HANDLED_STATUSES | {NodeStatus.SUCCEEDED}
        and (s.node_instance_id == node_instance_id or s.step_name in names)
    ]
    return max(candidates, key=lambda s: s.attempt, default=None)


def needs_status_correction(row: StepExecution) -> bool:
    """Whether the row must be marked failed: it was recorded from the state's exit."""
    return row.status == NodeStatus.SUCCEEDED


def failure_handled_marker(detail: dict[str, Any]) -> dict[str, Any]:
    """What the row keeps from the event: how it was handled, and the error."""
    cause = str(detail.get("cause") or "")
    return {
        "handling": str(detail.get("handling") or ""),
        "error": str(detail.get("error") or ""),
        "cause": cause[:_MAX_CAUSE],
        "occurred_at": str(detail.get("occurred_at") or ""),
    }
