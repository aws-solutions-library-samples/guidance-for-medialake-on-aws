"""Interrupt and action routes.

``GET /agents/interrupts/{interruptId}`` backs the interrupt page, readable by
anyone who satisfies the interrupt's approverRule. ``GET /agents/actions/{actionId}``
reads one action. ``POST /agents/actions/{actionId}/decision`` records a user's
approve/reject — userJwt only: a request context from either gateway client is
refused with FORBIDDEN, and an actor who does not satisfy the interrupt's
approverRule gets NOT_APPROVER.

The by-id reads resolve the owning run from the id through the tenant-scoped
GSI1 overload the repositories carry (``InterruptRepository.get_by_id`` /
``ActionRepository.get_by_id``), so a cross-tenant id answers 404: a
wrong-tenant id keys a different partition and is not found.
"""

from __future__ import annotations

from aws_lambda_powertools import Logger
from domain.actions import ActionService
from domain.errors import FabricError, FabricErrorCode, SharedErrorCode
from handler import app, tracer
from infra.fabric_repositories import ActionRepository, InterruptRepository

from models import ActionDecisionRequest
from routes import _factory
from shared_utilities import (
    get_current_context,
    json_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.exceptions import ForbiddenError, NotFoundError

logger = Logger(child=True)


def _path_id(raw: str) -> str:
    """An action or interrupt id from the URL, percent-decoded.

    ag-ui-strands mints approval ids like ``v1:before_tool_call:<toolUseId>:<uuid>``; the
    browser sends them encodeURIComponent'd, and the path parameter arrives still encoded
    (``v1%3Abefore_tool_call...``), so the lookup missed and Approve failed with "action
    ... not found" (test deployment). Decoding an id that has no escapes changes nothing.
    """
    from urllib.parse import unquote

    return unquote(raw)


def _reject_gateway_context() -> None:
    """A decision takes a user token only; a gateway context is refused."""
    ctx = get_current_context()
    acting_service = getattr(ctx, "principal_id", "") or ""
    if ctx.is_service or acting_service in ("agents-gateway", "agents-external-gateway"):
        raise ForbiddenError("only a signed-in user decides")


def _interrupt_view(interrupt) -> dict:
    """``RunInterrupt`` projection."""
    return {
        "interruptId": interrupt.interrupt_id,
        "runId": interrupt.run_id,
        "kind": interrupt.kind.value if hasattr(interrupt.kind, "value") else interrupt.kind,
        "status": (
            interrupt.status.value if hasattr(interrupt.status, "value") else interrupt.status
        ),
        "message": interrupt.message,
        "responseSchema": getattr(interrupt, "response_schema", None),
        "url": interrupt.url,
        "expiresAt": interrupt.expires_at,
        "openedAt": interrupt.opened_at,
    }


def _action_view(action) -> dict:
    """``Action`` projection."""
    return {
        "id": action.action_id,
        "runId": action.run_id,
        "invocationId": getattr(action, "invocation_id", None),
        "requestedBy": action.requested_by,
        "toolRef": action.tool_ref,
        "inputDigest": action.input_digest,
        "effectClass": (
            action.effect_class.value
            if hasattr(action.effect_class, "value")
            else action.effect_class
        ),
        "policyDecisionId": action.policy_decision_id,
        "idempotencyKey": action.idempotency_key,
        "approvalStatus": (
            action.approval_status.value
            if hasattr(action.approval_status, "value")
            else action.approval_status
        ),
        "status": action.status.value if hasattr(action.status, "value") else action.status,
        "expiresAt": getattr(action, "expires_at", None),
        "createdAt": action.created_at,
        "endedAt": getattr(action, "ended_at", None),
    }


def _satisfies_approver_rule(ctx, interrupt) -> bool:
    """Whether the caller satisfies the interrupt's approverRule.

    The rule is ``{rule: "actor", user_id, team_ids}``: the run's own
    actor, or a member of one of the approver teams. A rule the caller does not
    match is a NOT_APPROVER refusal.
    """
    rule = getattr(interrupt, "approver_rule", None) or {}
    # InterruptService writes the rule as the contract spells it (userId, teamIds); rows
    # written by other paths may carry snake_case. Read both.
    user_id = rule.get("userId", rule.get("user_id"))
    if user_id and user_id == ctx.user_id:
        return True
    rule_teams = set(rule.get("teamIds", rule.get("team_ids")) or [])
    caller_teams = set(getattr(ctx, "teams", []) or [])
    return bool(rule_teams & caller_teams)


@app.get("/agents/interrupts/<interrupt_id>")
@tracer.capture_method
def get_interrupt(interrupt_id: str):
    """One interrupt, readable by anyone who satisfies its approverRule."""
    interrupt_id = _path_id(interrupt_id)
    ctx = get_current_context()
    interrupt = InterruptRepository(_factory.TABLE_NAME).get_by_id(ctx.tenant_id, interrupt_id)
    if interrupt is None:
        raise NotFoundError(f"interrupt {interrupt_id} not found")
    if not _satisfies_approver_rule(ctx, interrupt):
        raise ForbiddenError("NOT_APPROVER: the caller may not see this interrupt")
    return json_response(_interrupt_view(interrupt), convert_case=False)


@app.get("/agents/actions")
@tracer.capture_method
def list_actions():
    """``ActionList``: the actions waiting for a decision the caller may make.
    An action with an approval interrupt follows its approverRule;
     any other (an OAuth scope approval) only its requester. ``status=all`` is
     not served yet (422)."""
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    status = params.get("status") or "pending"
    if status != "pending":
        raise FabricError(
            SharedErrorCode.VALIDATION_ERROR,
            "only status=pending is supported",
            details={"field": "status"},
        )
    interrupts = InterruptRepository(_factory.TABLE_NAME)
    out = []
    for action in ActionRepository(_factory.TABLE_NAME).list_pending(ctx.tenant_id):
        interrupt = interrupts.get_by_id(ctx.tenant_id, action.action_id)
        if interrupt is not None:
            allowed = _satisfies_approver_rule(ctx, interrupt)
        else:
            allowed = (action.requested_by or {}).get("id") == ctx.user_id
        if allowed:
            out.append(_action_view(action))
    return paginated_response(out, convert_case=False)


@app.get("/agents/actions/<action_id>")
@tracer.capture_method
def get_action(action_id: str):
    """One action (``Action``). A cross-tenant id is 404."""
    action_id = _path_id(action_id)
    ctx = get_current_context()
    action = ActionRepository(_factory.TABLE_NAME).get_by_id(ctx.tenant_id, action_id)
    if action is None:
        raise NotFoundError(f"action {action_id} not found")
    return json_response(_action_view(action), convert_case=False)


@app.post("/agents/actions/<action_id>/decision")
@tracer.capture_method
def decide_action(action_id: str):
    """Record a user's approve or reject on an action.

    userJwt only. The caller must satisfy the interrupt's approverRule
    (NOT_APPROVER otherwise). The decision is applied through ActionService
    (a pending, unexpired action only: 409 INTERRUPT_NOT_OPEN or
    APPROVAL_EXPIRED otherwise) and answers the action's interrupt. A chat run
    is then resumed by the browser with POST /agents/runs/{runId}/input
    (``resume`` run-input); any other run by the resume worker, dispatched here.
    """
    action_id = _path_id(action_id)
    _reject_gateway_context()
    body = parse_request_body(app, ActionDecisionRequest)
    ctx = get_current_context()

    actions = ActionRepository(_factory.TABLE_NAME)
    action = actions.get_by_id(ctx.tenant_id, action_id)
    if action is None:
        raise NotFoundError(f"action {action_id} not found")

    # An approval interrupt's id is its action's id (RunInput.interruptId).
    # A relayed copy has its own id and no action; the decision is applied at
    # the bottom of the chain.
    interrupts = InterruptRepository(_factory.TABLE_NAME)
    interrupt = interrupts.get_by_id(ctx.tenant_id, action_id)
    if interrupt is not None and not _satisfies_approver_rule(ctx, interrupt):
        raise FabricError(FabricErrorCode.NOT_APPROVER, "the caller may not decide this action")

    # An oauth-scope action is decided only by the user who started it.
    is_scope = getattr(action.effect_class, "value", action.effect_class) == "oauth-scope"
    if is_scope and (action.requested_by or {}).get("id") != ctx.user_id:
        raise FabricError(
            FabricErrorCode.NOT_APPROVER, "only the user who started the sign-in decides"
        )

    approval = actions.approval_for(action)
    if approval is None:
        raise FabricError(FabricErrorCode.INTERRUPT_NOT_OPEN, "the action has no pending approval")
    ActionService(repo=actions, clock=_factory.clock()).decide(
        action,
        approval,
        decision=body.decision,
        decided_by=ctx.user_id,
        reason=body.comment,
        decider_is_user=True,
    )

    if is_scope:
        from routes.oauth import on_scope_decision

        on_scope_decision(ctx.tenant_id, action, approved=body.decision == "approve")

    run = (
        _factory.run_repository().get(action.run_id, tenant_id=ctx.tenant_id)
        if action.run_id
        else None
    )
    is_chat = run is not None and getattr(run.kind, "value", run.kind) == "chat"
    if interrupt is not None and getattr(interrupt.status, "value", interrupt.status) == "open":
        service = _factory.interrupt_service(ctx.tenant_id)
        service.answer(
            interrupt,
            outcome="approved" if body.decision == "approve" else "rejected",
            answered_by=ctx.user_id,
        )
        if run is not None and not is_chat:
            service.resume(run)
        _resolve_relay_chain(ctx, interrupt, body.decision, service)
    return json_response(
        {
            "action": _action_view(action),
            "runId": action.run_id,
            "resume": "run-input" if is_chat else "resume-worker",
        },
        convert_case=False,
    )


def _resolve_relay_chain(ctx, interrupt, decision: str, service) -> None:
    """Answer every relayed copy above the decided interrupt, and resume
    the non-chat runs among them bottom up. A chat run at the top is
    resumed by its browser with its own copy's id."""
    from infra.delegation_ports import delegation_service

    relay = delegation_service(ctx.tenant_id)
    relay.resolve_chain(
        tenant_id=ctx.tenant_id,
        interrupt_id=interrupt.interrupt_id,
        outcome="approved" if decision == "approve" else "rejected",
        answered_by=ctx.user_id,
    )
    for run in relay.runs_to_resume(tenant_id=ctx.tenant_id, interrupt_id=interrupt.interrupt_id)[
        1:
    ]:
        if getattr(run.kind, "value", run.kind) != "chat":
            service.resume(run)
