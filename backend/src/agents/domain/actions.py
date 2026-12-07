"""Agent Fabric — ActionService (the action lifecycle).

A pure domain service. It opens an action before any side effect runs,
decides whether the action must pause for approval, moves it through
its phases with ``state_machines.advance_action`` only, binds an approval to a
single matching retry, accepts a decision only from a signed-in person
 on a pending, unexpired action, ends a rejection cancelled and
surfaces ``APPROVAL_REJECTED`` to the model, and leaves an
executing action alone when its run ends, taking its real outcome or sweeping
it to ``outcome-unknown`` after a 15-minute grace. A pre-executing
action is cancelled when its run ends.

Design: repositories, the clock and every collaborator are injected. Zero
boto3, zero I/O — the caller persists the mutated rows in its transaction.
Approvals are single-use; only people decide.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .errors import FabricError, FabricErrorCode, ForbiddenError
from .models import (
    Action,
    ActionStatus,
    ApprovalNeed,
    ApprovalRequest,
    ApprovalStatus,
    EffectClass,
    TenantAgentPolicy,
)
from .state_machines import advance_action

# [assumption] interim value, belongs with the tunable constants.
# An executing action with no outcome 15 minutes after its run
# ended is swept to outcome-unknown.
_RUN_END_GRACE_SECONDS = 15 * 60


@runtime_checkable
class Clock(Protocol):
    """A clock port: the current time as an ISO-8601 string."""

    def now_iso(self) -> str: ...


@runtime_checkable
class ActionRepository(Protocol):
    """A repository port for Action and ApprovalRequest."""

    def put_action(self, action: Action) -> None: ...
    def put_approval(self, approval: ApprovalRequest) -> None: ...


class DecisionResult:
    """What a recorded decision means for the run that resumes.

    ``tool_error_code`` is the model-facing tool error of a rejection
    (``APPROVAL_REJECTED``); it is ``None`` for an approval.
    ``resume_via`` names how a resume happens, for the caller.
    """

    __slots__ = ("decision", "tool_error_code")

    def __init__(self, decision: str, tool_error_code: FabricErrorCode | None) -> None:
        self.decision = decision
        self.tool_error_code = tool_error_code


def _iso_lt(a: str, b: str) -> bool:
    """True when ISO-8601 instant ``a`` is strictly before ``b``.

    Lexicographic compare is correct for the normalised UTC ``...Z`` form the
    Fabric writes; a trailing ``Z`` sorts after an offset form, so normalise it.
    """
    return a.replace("Z", "+00:00") < b.replace("Z", "+00:00")


class ActionService:
    """The action lifecycle service."""

    def __init__(self, *, repo: ActionRepository, clock: Clock) -> None:
        self._repo = repo
        self._clock = clock

    # ---------------------------------------------------------------- open
    def open_action(
        self,
        *,
        action_id: str,
        tenant_id: str,
        run_id: str | None,
        invocation_id: str | None,
        requested_by: dict,
        tool_ref: str,
        input_digest: str,
        effect_class: EffectClass,
        policy_decision_id: str,
        idempotency_key: str,
        summary: str | None = None,
        resources: list[str] | None = None,
    ) -> Action:
        """Open an action in ``proposed``, before its side effect runs.

        A run-start or oauth-scope action has no invocation; an oauth-scope
        action started from the Me page also has no run.
        """
        action = Action(
            action_id=action_id,
            tenant_id=tenant_id,
            run_id=run_id,
            invocation_id=invocation_id,
            requested_by=requested_by,
            tool_ref=tool_ref,
            input_digest=input_digest,
            effect_class=effect_class,
            policy_decision_id=policy_decision_id,
            idempotency_key=idempotency_key,
            summary=summary,
            resources=resources or [],
            approval_status=ApprovalStatus.NOT_REQUIRED,
            status=ActionStatus.PROPOSED,
            created_at=self._clock.now_iso(),
        )
        self._repo.put_action(action)
        return action

    # ---------------------------------------------------------------- need
    def decide_approval_need(
        self,
        *,
        effect_class: EffectClass,
        tool_approval_need: ApprovalNeed,
        policy: TenantAgentPolicy,
    ) -> bool:
        """Whether an action pauses for approval.

        ``always`` always needs approval; ``never`` never does; ``policy``
        needs it only when the effect class is on the tenant's pinned list.
        """
        if tool_approval_need is ApprovalNeed.ALWAYS:
            return True
        if tool_approval_need is ApprovalNeed.NEVER:
            return False
        return effect_class in policy.approval_required_actions

    # ---------------------------------------------------------------- authorize
    def authorize(
        self,
        action: Action,
        *,
        needs_approval: bool,
        expires_at: str | None = None,
    ) -> Action:
        """Move ``proposed -> authorized`` and then to its next phase.

        When approval is needed the action goes to ``awaiting-approval`` with
        ``approval_status`` pending and ``expires_at`` set;
        otherwise it goes straight to ``executing``.
        """
        action.status = advance_action(action.status, ActionStatus.AUTHORIZED)
        if needs_approval:
            action.status = advance_action(action.status, ActionStatus.AWAITING_APPROVAL)
            action.approval_status = ApprovalStatus.PENDING
            action.expires_at = expires_at
        else:
            action.status = advance_action(action.status, ActionStatus.EXECUTING)
        self._repo.put_action(action)
        return action

    # ---------------------------------------------------------------- approval row
    def request_approval(
        self,
        action: Action,
        *,
        approval_id: str,
        interrupt_id: str | None,
        reason: str,
        approver_scope: dict,
    ) -> ApprovalRequest:
        """Record the ApprovalRequest asked for on an action."""
        approval = ApprovalRequest(
            approval_id=approval_id,
            action_id=action.action_id,
            tenant_id=action.tenant_id,
            run_id=action.run_id,
            interrupt_id=interrupt_id,
            reason=reason,
            approver_scope=approver_scope,
            requested_at=self._clock.now_iso(),
        )
        self._repo.put_approval(approval)
        return approval

    # ---------------------------------------------------------------- decide
    def decide(
        self,
        action: Action,
        approval: ApprovalRequest,
        *,
        decision: str,
        decided_by: str,
        reason: str | None = None,
        decider_is_user: bool = True,
    ) -> DecisionResult:
        """Record a person's approve/reject on a pending, unexpired action.

         An agent/gateway principal is refused with FORBIDDEN. A
         non-pending action is refused with INTERRUPT_NOT_OPEN, an expired one
         with APPROVAL_EXPIRED. On approve the action returns to ``authorized``;
        on reject it ends ``cancelled`` and the model gets
         ``APPROVAL_REJECTED``.
        """
        if not decider_is_user:
            raise ForbiddenError("only a signed-in user decides")

        if action.status is not ActionStatus.AWAITING_APPROVAL:
            raise FabricError(
                FabricErrorCode.INTERRUPT_NOT_OPEN,
                "a decision is accepted only on a pending action",
            )
        now = self._clock.now_iso()
        if action.expires_at is not None and not _iso_lt(now, action.expires_at):
            raise FabricError(
                FabricErrorCode.APPROVAL_EXPIRED,
                "the approval has expired",
            )

        approval.decision = decision  # type: ignore[assignment]
        approval.decision_reason = reason
        approval.decided_by = decided_by
        approval.decided_at = now

        if decision == "approve":
            # Back to authorized with approval approved; the
            # approved retry then starts it (``accept_approved_retry``).
            action.status = advance_action(action.status, ActionStatus.AUTHORIZED)
            action.approval_status = ApprovalStatus.APPROVED
            self._repo.put_action(action)
            self._repo.put_approval(approval)
            return DecisionResult("approve", None)

        # reject -> cancelled; the model gets APPROVAL_REJECTED.
        action.status = advance_action(action.status, ActionStatus.CANCELLED)
        action.approval_status = ApprovalStatus.REJECTED
        action.ended_at = now
        self._repo.put_action(action)
        self._repo.put_approval(approval)
        return DecisionResult("reject", FabricErrorCode.APPROVAL_REJECTED)

    # ---------------------------------------------------------------- retry
    def accept_approved_retry(
        self,
        action: Action,
        *,
        run_id: str | None,
        actor_id: str,
        tool_ref: str,
        input_digest: str,
    ) -> Action:
        """Accept the one approved retry, matched on run/actor/toolRef/digest.

        The retry is accepted only if the action is approved and not used
        yet, and all four match. Accepting it marks the approval used and moves
        the action to ``executing``. A re-use or a mismatch is
        refused with POLICY_DENIED.
        """
        if (
            action.approval_status is not ApprovalStatus.APPROVED
            or action.approval_used_at is not None
            or action.run_id != run_id
            or action.requested_by.get("id") != actor_id
            or action.tool_ref != tool_ref
            or action.input_digest != input_digest
        ):
            raise FabricError(
                FabricErrorCode.POLICY_DENIED,
                "an approval is bound to one matching call and used once",
            )
        action.status = advance_action(action.status, ActionStatus.EXECUTING)
        action.approval_used_at = self._clock.now_iso()
        self._repo.put_action(action)
        return action

    # ---------------------------------------------------------------- outcomes
    def record_outcome(self, action: Action, *, outcome: ActionStatus) -> Action:
        """Record an executing action's terminal outcome.

        Accepted even when the run has ended since the call started.
        """
        action.status = advance_action(action.status, outcome)
        action.ended_at = self._clock.now_iso()
        self._repo.put_action(action)
        return action

    # ``complete`` is an alias for the happy-path outcome write.
    complete = record_outcome

    def on_run_ended(
        self,
        action: Action,
        *,
        run_terminal_reason: str,
        run_ended_at: str,
    ) -> Action:
        """Apply a run's end to one of its actions.

        A pre-executing action (proposed, authorized, awaiting-approval) ends
        ``cancelled``, with the run's reason in ``outcomeDetail`` and, for an
        awaiting one, ``approval_status`` expired. An executing
        action is left untouched — its call is in flight.
        """
        if action.status is ActionStatus.EXECUTING:
            return action
        was_awaiting = action.status is ActionStatus.AWAITING_APPROVAL
        action.status = advance_action(action.status, ActionStatus.CANCELLED)
        if was_awaiting:
            action.approval_status = ApprovalStatus.EXPIRED
        action.outcome_detail = run_terminal_reason
        action.ended_at = run_ended_at
        self._repo.put_action(action)
        return action

    def sweep_executing_after_run_end(self, action: Action, *, run_ended_at: str) -> bool:
        """End a stuck executing action ``outcome-unknown`` after the grace.

        Returns True when it was swept. Only an action still ``executing`` 15
        minutes after its run ended is swept, with ``outcomeDetail``
        ``no-outcome-after-run-end``.
        """
        if action.status is not ActionStatus.EXECUTING:
            return False
        from datetime import datetime

        ended = datetime.fromisoformat(run_ended_at.replace("Z", "+00:00"))
        now = datetime.fromisoformat(self._clock.now_iso().replace("Z", "+00:00"))
        if (now - ended).total_seconds() < _RUN_END_GRACE_SECONDS:
            return False
        action.status = advance_action(action.status, ActionStatus.OUTCOME_UNKNOWN)
        action.outcome_detail = "no-outcome-after-run-end"
        action.ended_at = self._clock.now_iso()
        self._repo.put_action(action)
        return True
