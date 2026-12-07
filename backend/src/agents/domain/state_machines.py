"""Agent Fabric state machines — Run, RunInterrupt and Action.

Pure transition functions. Each validates a requested move against the
entity's state machine and
either returns the new status or raises ``TransitionRefused`` with the
FabricErrorCode an API/gateway surface would return.

The governing invariant: a run or action ends in
exactly one terminal status, written once, and nothing moves it afterwards.
An interrupt resolves once.

Zero AWS imports, no I/O — the caller persists the result in its transaction.
"""

from __future__ import annotations

from .errors import FabricErrorCode, SharedErrorCode, TransitionRefused
from .models import ActionStatus, InterruptStatus, RunKind, RunStatus

# -----------------------------------------------------------------------------
# Run
# -----------------------------------------------------------------------------

_RUN_TERMINAL: frozenset[RunStatus] = frozenset(
    {
        RunStatus.COMPLETED,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
        RunStatus.PARTIAL,
        RunStatus.OUTCOME_UNKNOWN,
    }
)

_RUN_AWAITING: frozenset[RunStatus] = frozenset(
    {RunStatus.AWAITING_APPROVAL, RunStatus.AWAITING_AUTHORIZATION, RunStatus.AWAITING_INPUT}
)

# Every legal edge of the run state machine, keyed by the open status it
# leaves. Creation (T1 starting, T2 awaiting-approval, T15 an external run's
# running) is not a move and is not listed.
_RUN_EDGES: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.STARTING: frozenset(
        {
            RunStatus.RUNNING,  # T3 first ingest batch
            *_RUN_AWAITING,  # T4, T5, T6 a pause before the first batch
            RunStatus.CANCELLED,  # T8
            RunStatus.FAILED,  # T16 runtime never started
            RunStatus.OUTCOME_UNKNOWN,  # T12 reconciliation
        }
    ),
    RunStatus.RUNNING: frozenset(
        {
            *_RUN_AWAITING,  # T4, T5, T6
            RunStatus.CANCELLED,  # T8
            RunStatus.COMPLETED,  # T9
            RunStatus.FAILED,  # T10 terminal batch or no resume
            RunStatus.PARTIAL,  # T11 terminal batch or limit
            RunStatus.OUTCOME_UNKNOWN,  # T12
        }
    ),
    # T7 answered and resumed; T13 a high-cost start approved goes to starting
    # T8 cancel or expiry, and T14 a high-cost start rejected, end
    # cancelled. A paused run never completes, fails or ends partial directly.
    RunStatus.AWAITING_APPROVAL: frozenset(
        {RunStatus.RUNNING, RunStatus.STARTING, RunStatus.CANCELLED}
    ),
    RunStatus.AWAITING_AUTHORIZATION: frozenset({RunStatus.RUNNING, RunStatus.CANCELLED}),
    RunStatus.AWAITING_INPUT: frozenset({RunStatus.RUNNING, RunStatus.CANCELLED}),
}


def advance_run(
    current: RunStatus,
    target: RunStatus,
    *,
    kind: RunKind | None = None,
) -> RunStatus:
    """Advance a run's status, or refuse with RUN_NOT_OPEN (409).

    - A terminal run never moves again.
    - An external run never enters an awaiting-* status.
    - Otherwise only the SM-1 edges in ``_RUN_EDGES`` are legal.
    """
    if current in _RUN_TERMINAL:
        raise TransitionRefused(
            FabricErrorCode.RUN_NOT_OPEN,
            from_status=current.value,
            to_status=target.value,
            message=f"run is terminal ({current.value}); exactly one terminal status",
        )

    if kind is RunKind.EXTERNAL and target in _RUN_AWAITING:
        raise TransitionRefused(
            FabricErrorCode.RUN_NOT_OPEN,
            from_status=current.value,
            to_status=target.value,
            message="an external run never pauses",
        )

    if target in _RUN_EDGES.get(current, frozenset()):
        return target

    raise TransitionRefused(
        FabricErrorCode.RUN_NOT_OPEN,
        from_status=current.value,
        to_status=target.value,
    )


# -----------------------------------------------------------------------------
# RunInterrupt
# -----------------------------------------------------------------------------

_INTERRUPT_TERMINAL: frozenset[InterruptStatus] = frozenset(
    {InterruptStatus.ANSWERED, InterruptStatus.EXPIRED, InterruptStatus.ABANDONED}
)


def advance_interrupt(current: InterruptStatus, target: InterruptStatus) -> InterruptStatus:
    """Advance an interrupt's status, or refuse.

    Only an open interrupt resolves, to exactly one of answered,
    expired or abandoned. A resolved interrupt never moves
    again -> INTERRUPT_NOT_OPEN.
    """
    if current is not InterruptStatus.OPEN:
        raise TransitionRefused(
            FabricErrorCode.INTERRUPT_NOT_OPEN,
            from_status=current.value,
            to_status=target.value,
            message=f"interrupt is {current.value}; only an open interrupt resolves",
        )
    if target not in _INTERRUPT_TERMINAL:
        raise TransitionRefused(
            FabricErrorCode.INTERRUPT_NOT_OPEN,
            from_status=current.value,
            to_status=target.value,
        )
    return target


# -----------------------------------------------------------------------------
# Action
# -----------------------------------------------------------------------------

_ACTION_TERMINAL: frozenset[ActionStatus] = frozenset(
    {
        ActionStatus.COMPLETED,
        ActionStatus.FAILED,
        ActionStatus.CANCELLED,
        ActionStatus.PARTIAL,
        ActionStatus.OUTCOME_UNKNOWN,
    }
)

# Every legal edge of the action state machine. An executing action never ends
# cancelled: its call is in flight, so it waits for its outcome or ends
# outcome-unknown.
_ACTION_EDGES: dict[ActionStatus, frozenset[ActionStatus]] = {
    # T2 policy allows; T11 run ended.
    ActionStatus.PROPOSED: frozenset({ActionStatus.AUTHORIZED, ActionStatus.CANCELLED}),
    # T3 call starts; T4 approval needed; T11 run ended or dismissed.
    ActionStatus.AUTHORIZED: frozenset(
        {ActionStatus.EXECUTING, ActionStatus.AWAITING_APPROVAL, ActionStatus.CANCELLED}
    ),
    # T5 approved (back to authorized, then T3 on the approved retry); T6
    # rejected or expired and T12 run ended first, both cancelled.
    ActionStatus.AWAITING_APPROVAL: frozenset({ActionStatus.AUTHORIZED, ActionStatus.CANCELLED}),
    # T7 to T10.
    ActionStatus.EXECUTING: frozenset(
        {
            ActionStatus.COMPLETED,
            ActionStatus.FAILED,
            ActionStatus.PARTIAL,
            ActionStatus.OUTCOME_UNKNOWN,
        }
    ),
}


def advance_action(current: ActionStatus, target: ActionStatus) -> ActionStatus:
    """Advance an action's status, or refuse with 409 CONFLICT.

    - A terminal action never moves again: a second terminal write is refused.
    - Otherwise only the SM-3 edges in ``_ACTION_EDGES`` are legal.
    """
    if current in _ACTION_TERMINAL:
        raise TransitionRefused(
            SharedErrorCode.CONFLICT,
            from_status=current.value,
            to_status=target.value,
            message=f"action is terminal ({current.value}); exactly one terminal status",
        )

    if target in _ACTION_EDGES.get(current, frozenset()):
        return target

    raise TransitionRefused(
        SharedErrorCode.CONFLICT,
        from_status=current.value,
        to_status=target.value,
    )
