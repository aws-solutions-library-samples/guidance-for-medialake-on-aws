"""delegation routes.

``POST /agents/delegations`` is ``delegate_to_capability`` and
``GET /agents/delegations/{delegationId}`` is ``get_delegation_result``. Both
are called only by a gateway's Media Lake target: the caller must be the
gateway's service principal, acting for a user.

The parent run comes from ``X-ML-Run-Id``, a value only the interceptor sets,
never from the tool input. The custom authorizer's GatewayClientStrategy bound
the call to that run, and this route checks it again: the run must exist
in the caller's tenant, belong to the acting user and be open.

A granted delegation is queued for the delegation worker, which invokes the
child's IAM-inbound runtime on ``live``.
"""

from __future__ import annotations

import json
import os
from typing import Any

from domain.errors import FabricError, FabricErrorCode
from handler import app, tracer

from routes.registry import _body, _idempotent, _permissions
from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import ForbiddenError

RUN_ID_HEADER = "x-ml-run-id"
#: The gateways' service principals: the internal and external gateway
#: clients (GatewayClientStrategy).
GATEWAY_PRINCIPALS = frozenset({"agents-gateway", "agents-external-gateway"})
_queue_client = None


def _bound_run_id() -> str:
    headers = {k.lower(): v for k, v in (app.current_event.headers or {}).items()}
    return str(headers.get(RUN_ID_HEADER) or "").strip()


def _require_gateway(ctx: Any) -> None:
    """Agents never call each other directly; users never call these."""
    if (
        getattr(ctx, "principal_type", "user") != "service"
        or ctx.principal_id not in GATEWAY_PRINCIPALS
    ):
        raise ForbiddenError("delegations are called only through the gateway")
    if not ctx.user_id:
        raise ForbiddenError("a delegation acts for a user")


def _service(tenant_id: str):
    from infra.delegation_ports import delegation_service

    return delegation_service(tenant_id)


def _dispatch(tenant_id: str, run_id: str) -> None:
    """Queue the child's start for the delegation worker."""
    global _queue_client
    url = os.environ.get("AGENTS_DELEGATION_QUEUE_URL", "")
    if not url:
        raise RuntimeError("AGENTS_DELEGATION_QUEUE_URL is not configured")
    if _queue_client is None:
        import boto3

        _queue_client = boto3.client("sqs")
    _queue_client.send_message(
        QueueUrl=url, MessageBody=json.dumps({"tenantId": tenant_id, "runId": run_id})
    )


@app.post("/agents/delegations")
@tracer.capture_method
def create_delegation():
    ctx = get_current_context()
    _require_gateway(ctx)
    body = _body()
    parent_run_id = _bound_run_id()

    def produce():
        grant, child = _service(ctx.tenant_id).request(
            tenant_id=ctx.tenant_id,
            parent_run_id=parent_run_id,
            actor_id=ctx.user_id,
            permissions=_permissions_with_invoke(ctx),
            body=body,
        )
        _dispatch(ctx.tenant_id, child.run_id)
        return {
            "delegationId": grant.delegation_id,
            "childRunId": child.run_id,
            "status": "started",
        }, 201

    try:
        answer, status = _idempotent(
            ctx, f"POST /agents/delegations {parent_run_id}", body, produce
        )
    except FabricError as exc:
        return _refusal(exc)
    return json_response(answer, status_code=status, convert_case=False)


@app.get("/agents/delegations/<delegation_id>")
@tracer.capture_method
def get_delegation(delegation_id: str):
    ctx = get_current_context()
    _require_gateway(ctx)
    try:
        view = _service(ctx.tenant_id).result(
            tenant_id=ctx.tenant_id, bound_run_id=_bound_run_id(), delegation_id=delegation_id
        )
    except FabricError as exc:
        return _refusal(exc)
    return json_response(view, convert_case=False)


#: Refusals the model can act on. The gateway turns any 4xx from this target
#: into a generic "internal error", so these answer 200 with the delegation error and the
#: interceptor lifts it into an MCP error result.
TOOL_REFUSALS = frozenset({FabricErrorCode.DELEGATION_DENIED, FabricErrorCode.LIMIT_EXCEEDED})


def _refusal(exc: FabricError):
    if exc.code not in TOOL_REFUSALS:
        raise exc
    code = getattr(exc.code, "value", exc.code)
    return json_response(
        {"status": "refused", "error": {"code": code, "message": str(exc.message)}},
        status_code=200,
        convert_case=False,
    )


def _permissions_with_invoke(ctx: Any) -> set[str]:
    """The exact names the delegation checks, from the caller's grants (wildcards too)."""
    from shared_utilities.permissions import permission_granted

    granted = list(getattr(ctx, "permissions", []) or [])
    names = set(_permissions(ctx))
    if permission_granted(granted, "agents:invoke"):
        names.add("agents:invoke")
    return names
