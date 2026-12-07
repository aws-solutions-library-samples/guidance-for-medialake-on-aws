"""Reconciliation (test first).

A run or action still without a terminal record 24 hours past its deadline or
expiresAt is closed by reconciliation, and each one counts toward
MissingTerminalRecords (A18). Statuses follow the state machines: a run that is
starting or running ends outcome-unknown; a paused run, which may
not end outcome-unknown, is cancelled; an executing action ends outcome-unknown
and any other open action is cancelled. outcomeDetail / terminalReason is
``no-terminal-record``.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from domain import models as m
from domain.reconciliation import (
    GRACE_SECONDS,
    action_due_at,
    reconcile_action,
    reconcile_run,
    run_due_at,
)

T0 = datetime(2026, 11, 5, 0, 0, 0)


def iso(dt: datetime) -> str:
    return dt.isoformat() + "Z"


def _run(**kw) -> m.Run:
    base = {
        "run_id": "run-1",
        "tenant_id": "t-1",
        "kind": m.RunKind.CHAT,
        "status": m.RunStatus.RUNNING,
        "actor": {"type": "user", "id": "u-1", "on_behalf_of": None},
        "root_run_id": "run-1",
        "root_run_kind": m.RunKind.CHAT,
        "remaining_delegation_depth": 3,
        "policy_snapshot_id": "ps",
        "cap": {"permissions": None, "source": "none"},
        "teams": {"team_ids": [], "source": "token-claim", "taken_at": "t"},
        "memory_enabled": False,
        "trace_id": "tr",
        "correlation_id": "co",
        "deadline": iso(T0 + timedelta(minutes=5)),
        "expires_at": iso(T0 + timedelta(minutes=5)),
        "started_at": iso(T0),
    }
    base.update(kw)
    return m.Run(**base)


def _action(**kw) -> m.Action:
    base = {
        "action_id": "act-1",
        "tenant_id": "t-1",
        "run_id": "run-1",
        "invocation_id": "inv-1",
        "requested_by": {"type": "agent", "id": "a-1"},
        "tool_ref": "medialake-api___update_asset_details",
        "input_digest": "d",
        "effect_class": m.EffectClass.WRITE,
        "policy_decision_id": "p",
        "idempotency_key": "run-1:tc-1",
        "status": m.ActionStatus.EXECUTING,
        "created_at": iso(T0),
    }
    base.update(kw)
    return m.Action(**base)


def test_the_grace_is_24_hours_past_the_later_of_deadline_and_expiry():
    assert GRACE_SECONDS == 24 * 3600
    run = _run(expires_at=iso(T0 + timedelta(hours=2)))
    assert run_due_at(run) == iso(T0 + timedelta(hours=26))
    assert action_due_at(_action()) == iso(T0 + timedelta(hours=24))
    assert action_due_at(_action(expires_at=iso(T0 + timedelta(hours=24)))) == iso(
        T0 + timedelta(hours=48)
    )


def test_an_external_run_is_due_after_its_lifetime_cap_BR13_3():
    run = _run(
        kind=m.RunKind.EXTERNAL,
        root_run_kind=m.RunKind.EXTERNAL,
        deadline=None,
        expires_at=iso(T0 + timedelta(hours=8)),
    )
    assert run_due_at(run) == iso(T0 + timedelta(days=7, hours=24))


def test_a_running_run_past_the_grace_ends_outcome_unknown():
    run = _run()
    assert reconcile_run(run, now=iso(T0 + timedelta(hours=24))) is None  # not yet due
    closed = reconcile_run(run, now=iso(T0 + timedelta(hours=25)))
    assert closed.status is m.RunStatus.OUTCOME_UNKNOWN
    assert closed.terminal_reason == "no-terminal-record"
    assert closed.ended_at == iso(T0 + timedelta(hours=25))


def test_a_paused_run_past_the_grace_is_cancelled():
    run = _run(status=m.RunStatus.AWAITING_INPUT, open_interrupt_id="int-1")
    closed = reconcile_run(run, now=iso(T0 + timedelta(hours=25)))
    assert closed.status is m.RunStatus.CANCELLED
    assert closed.terminal_reason == "no-terminal-record"
    assert closed.open_interrupt_id is None


@pytest.mark.parametrize(
    "status", [m.RunStatus.COMPLETED, m.RunStatus.FAILED, m.RunStatus.CANCELLED]
)
def test_a_terminal_run_is_left_alone(status):
    assert reconcile_run(_run(status=status), now=iso(T0 + timedelta(days=3))) is None


def test_an_executing_action_ends_outcome_unknown_and_an_open_one_is_cancelled_BR9_9():
    late = iso(T0 + timedelta(hours=25))
    executing = reconcile_action(_action(), now=late, run_open=False)
    assert executing.status is m.ActionStatus.OUTCOME_UNKNOWN
    assert executing.outcome_detail == "no-terminal-record"
    waiting = reconcile_action(
        _action(status=m.ActionStatus.AWAITING_APPROVAL), now=late, run_open=False
    )
    assert waiting.status is m.ActionStatus.CANCELLED
    assert waiting.approval_status is m.ApprovalStatus.EXPIRED


def test_an_action_of_an_open_run_waits_for_its_run():
    assert reconcile_action(_action(), now=iso(T0 + timedelta(hours=25)), run_open=True) is None


def test_a_finished_action_is_left_alone():
    done = _action(status=m.ActionStatus.COMPLETED)
    assert reconcile_action(done, now=iso(T0 + timedelta(days=3)), run_open=False) is None
