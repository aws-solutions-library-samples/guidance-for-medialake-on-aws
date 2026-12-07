"""Reconciliation.

Runs and actions that still have no terminal record 24 hours past their
deadline or expiresAt are closed here, and each counts toward the
``MissingTerminalRecords`` metric (``Target`` run or action) that alarm A18
watches. The usual paths close almost everything first: the runtime-start
watchdog and the resume watchdog, interrupt expiry and the
15-minute outcome grace for an executing action. Reconciliation is the
net under them.

Statuses follow the state machines:

- a run that is ``starting`` or ``running`` ends ``outcome-unknown``;
  a paused run (``awaiting-*``), which may not, is ``cancelled``; its open
  interrupt is dropped from the run (the interrupt row is abandoned by the
  caller);
- an ``executing`` action ends ``outcome-unknown`` (its side effect may have
  happened); any other open action is ``cancelled``, an awaiting approval
  ``expired``. An action of a run that is still open waits for its run.

The reason / outcomeDetail is ``no-terminal-record``. Pure: no I/O.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from .models import Action, ActionStatus, ApprovalStatus, Run, RunKind, RunStatus
from .state_machines import advance_action, advance_run

#: The grace past deadline / expiresAt.
GRACE_SECONDS = 24 * 3600
#: An external run's lifetime cap.
EXTERNAL_LIFETIME_SECONDS = 7 * 24 * 3600
REASON = "no-terminal-record"

_RUN_TERMINAL = frozenset(
    {
        RunStatus.COMPLETED,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
        RunStatus.PARTIAL,
        RunStatus.OUTCOME_UNKNOWN,
    }
)
_RUN_PAUSED = frozenset(
    {RunStatus.AWAITING_INPUT, RunStatus.AWAITING_APPROVAL, RunStatus.AWAITING_AUTHORIZATION}
)
_ACTION_TERMINAL = frozenset(
    {
        ActionStatus.COMPLETED,
        ActionStatus.FAILED,
        ActionStatus.CANCELLED,
        ActionStatus.PARTIAL,
        ActionStatus.OUTCOME_UNKNOWN,
    }
)


def _at(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _fmt(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def run_due_at(run: Run) -> str:
    """When a run with no terminal record is reconciled."""
    if run.kind is RunKind.EXTERNAL:
        end = _at(run.started_at) + timedelta(seconds=EXTERNAL_LIFETIME_SECONDS)
    else:
        times = [_at(t) for t in (run.deadline, run.expires_at) if t]
        end = max(times) if times else _at(run.started_at)
    return _fmt(end + timedelta(seconds=GRACE_SECONDS))


def action_due_at(action: Action) -> str:
    """When an action with no terminal record is reconciled."""
    base = _at(action.expires_at) if action.expires_at else _at(action.created_at)
    return _fmt(base + timedelta(seconds=GRACE_SECONDS))


def is_run_terminal(run: Run) -> bool:
    return run.status in _RUN_TERMINAL


def reconcile_run(run: Run, *, now: str) -> Run | None:
    """The closed run, or None when it is terminal or not yet due."""
    if run.status in _RUN_TERMINAL or _at(now) < _at(run_due_at(run)):
        return None
    target = RunStatus.CANCELLED if run.status in _RUN_PAUSED else RunStatus.OUTCOME_UNKNOWN
    return run.model_copy(
        update={
            "status": advance_run(run.status, target, kind=run.kind),
            "terminal_reason": run.terminal_reason or REASON,
            "ended_at": now,
            "open_interrupt_id": None,
        }
    )


def reconcile_action(action: Action, *, now: str, run_open: bool) -> Action | None:
    """The closed action, or None when it is terminal, not yet due, or its run is open."""
    if action.status in _ACTION_TERMINAL or run_open or _at(now) < _at(action_due_at(action)):
        return None
    if action.status is ActionStatus.EXECUTING:
        target = ActionStatus.OUTCOME_UNKNOWN
    else:
        target = ActionStatus.CANCELLED
    update = {
        "status": advance_action(action.status, target),
        "outcome_detail": REASON,
        "ended_at": now,
    }
    if action.status is ActionStatus.AWAITING_APPROVAL:
        update["approval_status"] = ApprovalStatus.EXPIRED
    return action.model_copy(update=update)
