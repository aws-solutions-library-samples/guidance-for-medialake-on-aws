"""Run / RunInterrupt / Action state machines (tests first).

Pure transition functions ``advance_run``, ``advance_interrupt`` and
``advance_action`` encode every ENT transition and refusal. A refused
transition raises a typed ``TransitionRefused`` carrying a ``FabricErrorCode``.
The core invariant: a run or action ends in exactly one
terminal status, and nothing moves it afterwards.

Tests first per the custom Testing Contract.

"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (str(_BACKEND / "src" / "agents"),):
    if _p not in sys.path:
        sys.path.insert(0, _p)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

from domain import models as m  # noqa: E402
from domain import state_machines as sm  # noqa: E402
from domain.errors import FabricErrorCode, SharedErrorCode, TransitionRefused  # noqa: E402


# ---------------------------------------------------------------- Run
def test_run_transitions_and_refusals():
    """Every Run transition the ENT state machine allows, and the refusals."""
    RS = m.RunStatus

    # starting -> running (first accepted batch)
    assert sm.advance_run(RS.STARTING, RS.RUNNING) == RS.RUNNING
    # running -> each awaiting (pause)
    assert sm.advance_run(RS.RUNNING, RS.AWAITING_APPROVAL) == RS.AWAITING_APPROVAL
    assert sm.advance_run(RS.RUNNING, RS.AWAITING_INPUT) == RS.AWAITING_INPUT
    assert sm.advance_run(RS.RUNNING, RS.AWAITING_AUTHORIZATION) == RS.AWAITING_AUTHORIZATION
    # starting -> awaiting-approval (high-cost start opens its interrupt)
    assert sm.advance_run(RS.STARTING, RS.AWAITING_APPROVAL) == RS.AWAITING_APPROVAL
    # awaiting-* -> running / starting (resume)
    assert sm.advance_run(RS.AWAITING_INPUT, RS.RUNNING) == RS.RUNNING
    assert sm.advance_run(RS.AWAITING_APPROVAL, RS.STARTING) == RS.STARTING
    # running -> each terminal
    for terminal in (RS.COMPLETED, RS.FAILED, RS.CANCELLED, RS.PARTIAL, RS.OUTCOME_UNKNOWN):
        assert sm.advance_run(RS.RUNNING, terminal) == terminal

    # starting -> cancelled, failed, outcome-unknown, and a
    # pause before the first batch.
    for target in (RS.CANCELLED, RS.FAILED, RS.OUTCOME_UNKNOWN, RS.AWAITING_INPUT):
        assert sm.advance_run(RS.STARTING, target) == target
    # A paused run only resumes or ends cancelled.
    assert sm.advance_run(RS.AWAITING_APPROVAL, RS.CANCELLED) == RS.CANCELLED

    # Refusal: SM-1 has no starting -> completed or partial; a run completes
    # only from running.
    for target in (RS.COMPLETED, RS.PARTIAL):
        with pytest.raises(TransitionRefused) as exc:
            sm.advance_run(RS.STARTING, target)
        assert exc.value.code == FabricErrorCode.RUN_NOT_OPEN
        assert exc.value.http_status == 409
    # Refusal: a paused run never completes or fails directly; only a high-cost
    # start (awaiting-approval) goes back to starting.
    for paused in (RS.AWAITING_APPROVAL, RS.AWAITING_AUTHORIZATION, RS.AWAITING_INPUT):
        for target in (RS.COMPLETED, RS.FAILED, RS.PARTIAL):
            with pytest.raises(TransitionRefused):
                sm.advance_run(paused, target)
    for paused in (RS.AWAITING_AUTHORIZATION, RS.AWAITING_INPUT):
        with pytest.raises(TransitionRefused):
            sm.advance_run(paused, RS.STARTING)

    # Refusal: running cannot go back to starting.
    with pytest.raises(TransitionRefused):
        sm.advance_run(RS.RUNNING, RS.STARTING)


def test_run_external_never_pauses():
    """An external run never enters an awaiting-* status (RunStatus kinds_never_paused)."""
    RS = m.RunStatus
    with pytest.raises(TransitionRefused) as exc:
        sm.advance_run(RS.RUNNING, RS.AWAITING_APPROVAL, kind=m.RunKind.EXTERNAL)
    assert exc.value.code == FabricErrorCode.RUN_NOT_OPEN
    # But an external run may still move running -> terminal.
    assert sm.advance_run(RS.RUNNING, RS.COMPLETED, kind=m.RunKind.EXTERNAL) == RS.COMPLETED


def test_interrupt_transitions_and_refusals():
    """Only an open interrupt can be answered, expired or abandoned."""
    IS = m.InterruptStatus
    assert sm.advance_interrupt(IS.OPEN, IS.ANSWERED) == IS.ANSWERED
    assert sm.advance_interrupt(IS.OPEN, IS.EXPIRED) == IS.EXPIRED
    assert sm.advance_interrupt(IS.OPEN, IS.ABANDONED) == IS.ABANDONED

    # An answered interrupt stays answered: no further move.
    for frm in (IS.ANSWERED, IS.EXPIRED, IS.ABANDONED):
        with pytest.raises(TransitionRefused) as exc:
            sm.advance_interrupt(frm, IS.EXPIRED)
        assert exc.value.code == FabricErrorCode.INTERRUPT_NOT_OPEN

    # open -> open is not a move.
    with pytest.raises(TransitionRefused):
        sm.advance_interrupt(IS.OPEN, IS.OPEN)


def test_action_transitions_and_refusals():
    """Action phases: proposed -> authorized -> awaiting-approval -> executing -> terminal."""
    AS = m.ActionStatus
    assert sm.advance_action(AS.PROPOSED, AS.AUTHORIZED) == AS.AUTHORIZED
    assert sm.advance_action(AS.AUTHORIZED, AS.AWAITING_APPROVAL) == AS.AWAITING_APPROVAL
    # An approval goes back to authorized; the approved retry is then allowed.
    assert sm.advance_action(AS.AWAITING_APPROVAL, AS.AUTHORIZED) == AS.AUTHORIZED
    # authorized may skip straight to executing when no approval is needed.
    assert sm.advance_action(AS.AUTHORIZED, AS.EXECUTING) == AS.EXECUTING
    # executing -> each outcome
    for terminal in (AS.COMPLETED, AS.FAILED, AS.PARTIAL, AS.OUTCOME_UNKNOWN):
        assert sm.advance_action(AS.EXECUTING, terminal) == terminal
    # run ends: a proposed/authorized/awaiting-approval action ends cancelled
    assert sm.advance_action(AS.PROPOSED, AS.CANCELLED) == AS.CANCELLED
    assert sm.advance_action(AS.AUTHORIZED, AS.CANCELLED) == AS.CANCELLED
    assert sm.advance_action(AS.AWAITING_APPROVAL, AS.CANCELLED) == AS.CANCELLED

    # Refusal (409 CONFLICT): an executing action never ends cancelled,
    # because its call is in flight (a review ruling on the action state machine).
    with pytest.raises(TransitionRefused) as exc:
        sm.advance_action(AS.EXECUTING, AS.CANCELLED)
    assert exc.value.code == SharedErrorCode.CONFLICT
    assert exc.value.http_status == 409
    # Refusal: an approval never starts the call by itself.
    with pytest.raises(TransitionRefused):
        sm.advance_action(AS.AWAITING_APPROVAL, AS.EXECUTING)
    # Refusal: cannot run backwards.
    with pytest.raises(TransitionRefused):
        sm.advance_action(AS.EXECUTING, AS.PROPOSED)

    # Refusal: proposed cannot jump to completed without executing.
    with pytest.raises(TransitionRefused):
        sm.advance_action(AS.PROPOSED, AS.COMPLETED)


def test_one_terminal_status():
    """A terminal run/action/interrupt cannot move again."""
    RS = m.RunStatus
    AS = m.ActionStatus
    IS = m.InterruptStatus

    # A terminal run refuses any further transition — including another terminal.
    for terminal in (RS.COMPLETED, RS.FAILED, RS.CANCELLED, RS.PARTIAL, RS.OUTCOME_UNKNOWN):
        with pytest.raises(TransitionRefused) as exc:
            sm.advance_run(terminal, RS.RUNNING)
        assert exc.value.code == FabricErrorCode.RUN_NOT_OPEN
        with pytest.raises(TransitionRefused):
            sm.advance_run(terminal, RS.COMPLETED)

    # A terminal action refuses a second terminal write (409 CONFLICT -> RUN_NOT_OPEN).
    with pytest.raises(TransitionRefused):
        sm.advance_action(AS.COMPLETED, AS.FAILED)

    # A resolved interrupt refuses any move.
    with pytest.raises(TransitionRefused):
        sm.advance_interrupt(IS.ANSWERED, IS.ABANDONED)


def test_fabric_error_codes_T8_T9():
    """FabricErrorCode carries SERVER_LIMIT_REACHED; TerminalReason carries the timeout reasons."""
    # The new 409 error code.
    assert FabricErrorCode.SERVER_LIMIT_REACHED.value == "SERVER_LIMIT_REACHED"
    # Every vocabulary code is present.
    for code in (
        "MODEL_NOT_ALLOWED",
        "RUN_NOT_OPEN",
        "APPROVAL_REQUIRED",
        "APPROVAL_REJECTED",
        "APPROVAL_EXPIRED",
        "INTERRUPT_NOT_OPEN",
        "NOT_APPROVER",
        "AUTHORIZATION_REQUIRED",
        "POLICY_DENIED",
        "LIMIT_EXCEEDED",
        "SEQUENCE_GAP",
        "NO_HEALTHY_DEPLOYMENT",
    ):
        assert FabricErrorCode(code).value == code

    # The three new terminal reasons alongside the existing ones.
    for reason in ("model-unavailable", "tools-unavailable", "attempts-exceeded"):
        assert reason in m.TERMINAL_REASONS
    # The existing reasons remain known values.
    for reason in ("approval-rejected", "deadline-exceeded", "runtime-not-started"):
        assert reason in m.TERMINAL_REASONS
