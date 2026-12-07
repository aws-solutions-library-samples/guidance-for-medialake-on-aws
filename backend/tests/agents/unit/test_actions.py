"""ActionService (tests first).

Pure domain service for the action lifecycle: every side effect is an action
opened before it runs, it pauses for approval when its tool or the
tenant list requires it, an approval is single-use and bound to one
call, only a signed-in person decides on a pending, unexpired
action, a rejection reaches the model as a tool error and the action
ends cancelled, and an action still executing when its run ends
keeps its real outcome or ends outcome-unknown after a 15-minute grace.

Every status move goes through ``state_machines.advance_action``.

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

from domain import actions as act  # noqa: E402
from domain import models as m  # noqa: E402
from domain.errors import FabricError, FabricErrorCode, SharedErrorCode  # noqa: E402

# ----------------------------------------------------------------------------
# Fakes — a frozen clock and an in-memory Action/ApprovalRequest repository.
# ----------------------------------------------------------------------------

_NOW = "2026-10-25T20:00:00Z"
_LATER_14M = "2026-10-25T20:14:00Z"  # inside the 15-minute grace
_LATER_16M = "2026-10-25T20:16:00Z"  # past the 15-minute grace


class FakeClock:
    def __init__(self, now: str = _NOW) -> None:
        self._now = now

    def now_iso(self) -> str:
        return self._now

    def set(self, value: str) -> None:
        self._now = value


class FakeActionRepo:
    """Holds Action rows and ApprovalRequest rows."""

    def __init__(self) -> None:
        self.actions: dict[str, m.Action] = {}
        self.approvals: dict[str, m.ApprovalRequest] = {}

    def put_action(self, action: m.Action) -> None:
        self.actions[action.action_id] = action

    def get_action(self, action_id: str) -> m.Action | None:
        return self.actions.get(action_id)

    def put_approval(self, approval: m.ApprovalRequest) -> None:
        self.approvals[approval.approval_id] = approval

    def approval_for_action(self, action_id: str) -> m.ApprovalRequest | None:
        for a in self.approvals.values():
            if a.action_id == action_id:
                return a
        return None


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def repo() -> FakeActionRepo:
    return FakeActionRepo()


@pytest.fixture
def service(repo: FakeActionRepo, clock: FakeClock) -> act.ActionService:
    return act.ActionService(repo=repo, clock=clock)


def _tenant_policy(**over) -> m.TenantAgentPolicy:
    base = {"tenant_id": "t1"}
    base.update(over)
    return m.TenantAgentPolicy(**base)


# ----------------------------------------------------------------------------
# Every side effect is an action, opened before it runs.
# ----------------------------------------------------------------------------
def test_every_side_effect_is_action_BR9_1(service: act.ActionService, repo: FakeActionRepo):
    action = service.open_action(
        action_id="act-1",
        tenant_id="t1",
        run_id="run-1",
        invocation_id="inv-1",
        requested_by={"type": "user", "id": "u1"},
        tool_ref="s3.delete",
        input_digest="d1",
        effect_class=m.EffectClass.WRITE,
        policy_decision_id="pd-1",
        idempotency_key="idem-1",
    )
    # Opened in proposed before anything runs.
    assert action.status is m.ActionStatus.PROPOSED
    assert action.approval_status is m.ApprovalStatus.NOT_REQUIRED
    assert repo.get_action("act-1") is action
    assert action.created_at == _NOW

    # A run-start action has no invocation; an oauth-scope action from
    # the Me page has no run either.
    run_start = service.open_action(
        action_id="act-rs",
        tenant_id="t1",
        run_id="run-2",
        invocation_id=None,
        requested_by={"type": "agent", "id": "ag1"},
        tool_ref="run-start",
        input_digest="d2",
        effect_class=m.EffectClass.HIGH_COST_RUN,
        policy_decision_id="pd-2",
        idempotency_key="idem-2",
    )
    assert run_start.invocation_id is None

    scope = service.open_action(
        action_id="act-sc",
        tenant_id="t1",
        run_id=None,
        invocation_id=None,
        requested_by={"type": "user", "id": "u1"},
        tool_ref="oauth-scope",
        input_digest="d3",
        effect_class=m.EffectClass.OAUTH_SCOPE,
        policy_decision_id="pd-3",
        idempotency_key="idem-3",
    )
    assert scope.run_id is None


# ----------------------------------------------------------------------------
# An action pauses for approval when the tool always needs it, or when
# its effect class is on the tenant's pinned list.
# ----------------------------------------------------------------------------
def test_pauses_on_gated_action(service: act.ActionService, repo: FakeActionRepo):
    # always-approval tool: pauses whatever the list says.
    assert (
        service.decide_approval_need(
            effect_class=m.EffectClass.READ,
            tool_approval_need=m.ApprovalNeed.ALWAYS,
            policy=_tenant_policy(),
        )
        is True
    )
    # never: does not pause even for destructive.
    assert (
        service.decide_approval_need(
            effect_class=m.EffectClass.DESTRUCTIVE,
            tool_approval_need=m.ApprovalNeed.NEVER,
            policy=_tenant_policy(),
        )
        is False
    )
    # policy + effect class on the default list -> pauses (destructive is on it).
    assert (
        service.decide_approval_need(
            effect_class=m.EffectClass.DESTRUCTIVE,
            tool_approval_need=m.ApprovalNeed.POLICY,
            policy=_tenant_policy(),
        )
        is True
    )
    # policy + effect class NOT on the list -> does not pause (write is not on
    # the default list).
    assert (
        service.decide_approval_need(
            effect_class=m.EffectClass.WRITE,
            tool_approval_need=m.ApprovalNeed.POLICY,
            policy=_tenant_policy(approval_required_actions=[m.EffectClass.DESTRUCTIVE]),
        )
        is False
    )

    # authorizing a gated action moves it proposed -> authorized -> awaiting-approval
    # with approval_status pending.
    action = service.open_action(
        action_id="act-2",
        tenant_id="t1",
        run_id="run-1",
        invocation_id="inv-1",
        requested_by={"type": "user", "id": "u1"},
        tool_ref="s3.delete",
        input_digest="d1",
        effect_class=m.EffectClass.DESTRUCTIVE,
        policy_decision_id="pd-1",
        idempotency_key="idem-1",
    )
    service.authorize(action, needs_approval=True, expires_at="2026-10-26T20:00:00Z")
    assert action.status is m.ActionStatus.AWAITING_APPROVAL
    assert action.approval_status is m.ApprovalStatus.PENDING
    assert action.expires_at == "2026-10-26T20:00:00Z"

    # An ungated action goes authorized -> executing straight away.
    ungated = service.open_action(
        action_id="act-3",
        tenant_id="t1",
        run_id="run-1",
        invocation_id="inv-2",
        requested_by={"type": "user", "id": "u1"},
        tool_ref="s3.put",
        input_digest="d2",
        effect_class=m.EffectClass.WRITE,
        policy_decision_id="pd-1",
        idempotency_key="idem-2",
    )
    service.authorize(ungated, needs_approval=False)
    assert ungated.status is m.ActionStatus.EXECUTING
    assert ungated.approval_status is m.ApprovalStatus.NOT_REQUIRED


# ----------------------------------------------------------------------------
# An approval is bound to one call and used once.
# ----------------------------------------------------------------------------
def test_single_use_approval(service: act.ActionService, clock: FakeClock):
    action = service.open_action(
        action_id="act-4",
        tenant_id="t1",
        run_id="run-1",
        invocation_id="inv-1",
        requested_by={"type": "user", "id": "u1"},
        tool_ref="s3.delete",
        input_digest="digest-abc",
        effect_class=m.EffectClass.DESTRUCTIVE,
        policy_decision_id="pd-1",
        idempotency_key="idem-1",
    )
    service.authorize(action, needs_approval=True, expires_at="2026-10-26T20:00:00Z")
    approval = service.request_approval(
        action,
        approval_id="ap-1",
        interrupt_id="act-4",
        reason="destructive",
        approver_scope={"rule": "actor", "userId": "u1", "teamIds": []},
    )
    service.decide(action, approval, decision="approve", decided_by="u1", reason="ok")
    # An approval moves it back to authorized; the approved retry
    # then starts it.
    assert action.status is m.ActionStatus.AUTHORIZED
    assert action.approval_status is m.ApprovalStatus.APPROVED

    # The approved retry is accepted once, matched on run, actor, toolRef and
    # inputDigest, and marks the approval used.
    service.accept_approved_retry(
        action,
        run_id="run-1",
        actor_id="u1",
        tool_ref="s3.delete",
        input_digest="digest-abc",
    )
    assert action.status is m.ActionStatus.EXECUTING
    assert action.approval_used_at == _NOW

    # A second retry is refused with POLICY_DENIED (an approval is used once).
    with pytest.raises(FabricError) as exc:
        service.accept_approved_retry(
            action,
            run_id="run-1",
            actor_id="u1",
            tool_ref="s3.delete",
            input_digest="digest-abc",
        )
    assert exc.value.code == FabricErrorCode.POLICY_DENIED

    # A mismatched retry (wrong inputDigest) on a fresh approved action is also
    # refused with POLICY_DENIED (bound to one call).
    action2 = service.open_action(
        action_id="act-5",
        tenant_id="t1",
        run_id="run-1",
        invocation_id="inv-2",
        requested_by={"type": "user", "id": "u1"},
        tool_ref="s3.delete",
        input_digest="digest-xyz",
        effect_class=m.EffectClass.DESTRUCTIVE,
        policy_decision_id="pd-1",
        idempotency_key="idem-2",
    )
    service.authorize(action2, needs_approval=True, expires_at="2026-10-26T20:00:00Z")
    ap2 = service.request_approval(
        action2,
        approval_id="ap-2",
        interrupt_id="act-5",
        reason="destructive",
        approver_scope={"rule": "actor", "userId": "u1", "teamIds": []},
    )
    service.decide(action2, ap2, decision="approve", decided_by="u1", reason="ok")
    with pytest.raises(FabricError) as exc2:
        service.accept_approved_retry(
            action2,
            run_id="run-1",
            actor_id="u1",
            tool_ref="s3.delete",
            input_digest="WRONG",
        )
    assert exc2.value.code == FabricErrorCode.POLICY_DENIED


# ----------------------------------------------------------------------------
# Only a signed-in person decides, on a pending, unexpired action.
# ----------------------------------------------------------------------------
def test_people_only_decision(service: act.ActionService):
    action = service.open_action(
        action_id="act-6",
        tenant_id="t1",
        run_id="run-1",
        invocation_id="inv-1",
        requested_by={"type": "user", "id": "u1"},
        tool_ref="s3.delete",
        input_digest="d1",
        effect_class=m.EffectClass.DESTRUCTIVE,
        policy_decision_id="pd-1",
        idempotency_key="idem-1",
    )
    service.authorize(action, needs_approval=True, expires_at="2026-10-26T20:00:00Z")
    approval = service.request_approval(
        action,
        approval_id="ap-1",
        interrupt_id="act-6",
        reason="destructive",
        approver_scope={"rule": "actor", "userId": "u1", "teamIds": []},
    )

    # An agent / gateway principal can never answer -> FORBIDDEN.
    with pytest.raises(FabricError) as exc:
        service.decide(
            action,
            approval,
            decision="approve",
            decided_by="ag1",
            reason="x",
            decider_is_user=False,
        )
    assert exc.value.code == SharedErrorCode.FORBIDDEN
    assert exc.value.http_status == 403

    # A decision on a non-pending action is refused with INTERRUPT_NOT_OPEN.
    other = service.open_action(
        action_id="act-7",
        tenant_id="t1",
        run_id="run-1",
        invocation_id="inv-2",
        requested_by={"type": "user", "id": "u1"},
        tool_ref="s3.put",
        input_digest="d2",
        effect_class=m.EffectClass.WRITE,
        policy_decision_id="pd-1",
        idempotency_key="idem-2",
    )
    service.authorize(other, needs_approval=False)  # executing, not awaiting
    other_ap = m.ApprovalRequest(
        approval_id="ap-x",
        action_id="act-7",
        interrupt_id=None,
        reason="n/a",
        approver_scope={"rule": "actor", "userId": "u1", "teamIds": []},
        requested_at=_NOW,
    )
    with pytest.raises(FabricError) as exc2:
        service.decide(other, other_ap, decision="approve", decided_by="u1")
    assert exc2.value.code == FabricErrorCode.INTERRUPT_NOT_OPEN

    # An expired approval is refused with APPROVAL_EXPIRED.
    expired = service.open_action(
        action_id="act-8",
        tenant_id="t1",
        run_id="run-1",
        invocation_id="inv-3",
        requested_by={"type": "user", "id": "u1"},
        tool_ref="s3.delete",
        input_digest="d3",
        effect_class=m.EffectClass.DESTRUCTIVE,
        policy_decision_id="pd-1",
        idempotency_key="idem-3",
    )
    service.authorize(expired, needs_approval=True, expires_at="2020-01-01T00:00:00Z")
    expired_ap = service.request_approval(
        expired,
        approval_id="ap-e",
        interrupt_id="act-8",
        reason="destructive",
        approver_scope={"rule": "actor", "userId": "u1", "teamIds": []},
    )
    with pytest.raises(FabricError) as exc3:
        service.decide(expired, expired_ap, decision="approve", decided_by="u1")
    assert exc3.value.code == FabricErrorCode.APPROVAL_EXPIRED

    # A good approval records decider, reason and time, and audits before resume.
    good_ap = service.request_approval(
        action,
        approval_id="ap-ok",
        interrupt_id="act-6",
        reason="destructive",
        approver_scope={"rule": "actor", "userId": "u1", "teamIds": []},
    )
    service.decide(action, good_ap, decision="approve", decided_by="u1", reason="go")
    assert good_ap.decided_by == "u1"
    assert good_ap.decision == "approve"
    assert good_ap.decided_at == _NOW


# ----------------------------------------------------------------------------
# A rejected action ends cancelled (terminal, once).
# ----------------------------------------------------------------------------
def test_rejection_terminal_BR9_8(service: act.ActionService):
    action = service.open_action(
        action_id="act-9",
        tenant_id="t1",
        run_id="run-1",
        invocation_id="inv-1",
        requested_by={"type": "user", "id": "u1"},
        tool_ref="s3.delete",
        input_digest="d1",
        effect_class=m.EffectClass.DESTRUCTIVE,
        policy_decision_id="pd-1",
        idempotency_key="idem-1",
    )
    service.authorize(action, needs_approval=True, expires_at="2026-10-26T20:00:00Z")
    approval = service.request_approval(
        action,
        approval_id="ap-1",
        interrupt_id="act-9",
        reason="destructive",
        approver_scope={"rule": "actor", "userId": "u1", "teamIds": []},
    )
    result = service.decide(action, approval, decision="reject", decided_by="u1", reason="no")
    # The action ends cancelled, approval rejected, and the model
    # gets APPROVAL_REJECTED.
    assert action.status is m.ActionStatus.CANCELLED
    assert action.approval_status is m.ApprovalStatus.REJECTED
    assert action.ended_at == _NOW
    assert result.tool_error_code == m.FabricErrorCode.APPROVAL_REJECTED

    # A second terminal write is refused: 409 CONFLICT.
    with pytest.raises(FabricError) as exc:
        service.complete(action, outcome=m.ActionStatus.COMPLETED)
    assert exc.value.code == SharedErrorCode.CONFLICT
    assert exc.value.http_status == 409


# ----------------------------------------------------------------------------
# An executing action when its run ends keeps its outcome, or ends
# outcome-unknown after a 15-minute grace. A pre-executing action is cancelled.
# ----------------------------------------------------------------------------
def test_executing_action_after_run_ends_BR9_9(service: act.ActionService, clock: FakeClock):
    # An executing action: its run ends, but it is NOT cancelled.
    executing = service.open_action(
        action_id="act-10",
        tenant_id="t1",
        run_id="run-1",
        invocation_id="inv-1",
        requested_by={"type": "user", "id": "u1"},
        tool_ref="s3.delete",
        input_digest="d1",
        effect_class=m.EffectClass.DESTRUCTIVE,
        policy_decision_id="pd-1",
        idempotency_key="idem-1",
    )
    service.authorize(executing, needs_approval=False)
    assert executing.status is m.ActionStatus.EXECUTING
    run_ended_at = _NOW
    service.on_run_ended(executing, run_terminal_reason="cancelled", run_ended_at=run_ended_at)
    assert executing.status is m.ActionStatus.EXECUTING  # untouched

    # Its real outcome is still accepted after the run is terminal.
    service.record_outcome(executing, outcome=m.ActionStatus.COMPLETED)
    assert executing.status is m.ActionStatus.COMPLETED

    # A pre-executing (awaiting-approval) action is cancelled when the run ends,
    # with approval expired and the run's reason in outcomeDetail.
    pending = service.open_action(
        action_id="act-11",
        tenant_id="t1",
        run_id="run-1",
        invocation_id="inv-2",
        requested_by={"type": "user", "id": "u1"},
        tool_ref="s3.delete",
        input_digest="d2",
        effect_class=m.EffectClass.DESTRUCTIVE,
        policy_decision_id="pd-1",
        idempotency_key="idem-2",
    )
    service.authorize(pending, needs_approval=True, expires_at="2026-10-26T20:00:00Z")
    service.on_run_ended(pending, run_terminal_reason="cancelled", run_ended_at=run_ended_at)
    assert pending.status is m.ActionStatus.CANCELLED
    assert pending.approval_status is m.ApprovalStatus.EXPIRED
    assert pending.outcome_detail == "cancelled"

    # The 15-minute grace: an executing action with no outcome is NOT swept at
    # 14 minutes, but IS swept to outcome-unknown at 16 minutes.
    stuck = service.open_action(
        action_id="act-12",
        tenant_id="t1",
        run_id="run-1",
        invocation_id="inv-3",
        requested_by={"type": "user", "id": "u1"},
        tool_ref="s3.delete",
        input_digest="d3",
        effect_class=m.EffectClass.DESTRUCTIVE,
        policy_decision_id="pd-1",
        idempotency_key="idem-3",
    )
    service.authorize(stuck, needs_approval=False)
    service.on_run_ended(stuck, run_terminal_reason="cancelled", run_ended_at=run_ended_at)

    clock.set(_LATER_14M)
    assert service.sweep_executing_after_run_end(stuck, run_ended_at=run_ended_at) is False
    assert stuck.status is m.ActionStatus.EXECUTING

    clock.set(_LATER_16M)
    assert service.sweep_executing_after_run_end(stuck, run_ended_at=run_ended_at) is True
    assert stuck.status is m.ActionStatus.OUTCOME_UNKNOWN
    assert stuck.outcome_detail == "no-outcome-after-run-end"
