"""Connection and OAuth attempt routes.

- ``GET /agents/connections`` — the caller's own connections.
- ``POST /agents/connections`` — start (or restart) a connection's consent:
  ``{serverId, ownerScope?, scopes?}`` answers 201 OAuthAttemptStart. An
  AgentCore Identity outage is 503 with Retry-After.
- ``GET`` / ``DELETE /agents/connections/{id}`` — read; disconnect (revoked,
  forced sign-in next time).
- ``POST /agents/connections/{id}/reconnect`` — a new attempt, forced.
- ``GET /agents/oauth/attempts/{id}`` — only the starter reads it; the
  authorization URL appears once ready.
- ``POST /agents/oauth/complete`` — the landing route's ``{state,
  sessionReference}``; ACTOR_MISMATCH unless the signed-in user started it.

The authorization URL is returned only to its starter and never logged.
"""

from __future__ import annotations

from typing import Any

from domain.errors import FabricError, SharedErrorCode
from domain.oauth import Caller
from handler import app, tracer

from routes.registry import TABLE_NAME, _idempotent
from shared_utilities import get_current_context, json_response, paginated_response
from shared_utilities.permissions import permission_granted

_NAMES = ("agents:invoke", "agents:manage", "platform.agents:manage")


def _body() -> dict[str, Any]:
    raw = app.current_event.json_body
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise FabricError(
            SharedErrorCode.VALIDATION_ERROR, "the request body must be a JSON object"
        )
    return raw


def _caller(ctx: Any) -> Caller:
    granted = list(getattr(ctx, "permissions", []) or [])
    return Caller(
        tenant_id=ctx.tenant_id,
        user_id=str(ctx.user_id or ""),
        permissions={n for n in _NAMES if permission_granted(granted, n)},
    )


def _service(tenant_id: str):
    from infra import oauth_ports

    return oauth_ports.service(tenant_id, TABLE_NAME)


def connection_view(c: Any) -> dict[str, Any]:
    """Connection; the account label only to its owner."""
    return {
        "id": c.connection_id,
        "ownerScope": c.owner_scope.value,
        "serverId": c.server_id,
        "provider": c.provider,
        "grantedScopes": list(c.granted_scopes),
        "status": c.status.value,
        "lastAuthorizedAt": c.last_authorized_at,
        "accountLabel": c.account_label,
    }


@app.get("/agents/connections")
@tracer.capture_method
def list_connections():
    ctx = get_current_context()
    items = sorted(_service(ctx.tenant_id).list(_caller(ctx)), key=lambda c: c.connection_id)
    return paginated_response([connection_view(c) for c in items], convert_case=False)


@app.post("/agents/connections")
@tracer.capture_method
def start_connection():
    ctx = get_current_context()
    body = _body()
    server_id = str(body.get("serverId") or "")
    if not server_id:
        raise FabricError(
            SharedErrorCode.VALIDATION_ERROR, "serverId is required", details={"field": "serverId"}
        )

    def produce():
        view = _service(ctx.tenant_id).start(
            _caller(ctx),
            server_id=server_id,
            owner_scope=str(body.get("ownerScope") or "user"),
            scopes=[str(s) for s in body.get("scopes") or []] or None,
        )
        return view.to_api(), 201

    answer, status = _idempotent(ctx, "POST /agents/connections", body, produce)
    return json_response(answer, status_code=status, convert_case=False)


@app.get("/agents/connections/<connection_id>")
@tracer.capture_method
def get_connection(connection_id: str):
    ctx = get_current_context()
    return json_response(
        connection_view(_service(ctx.tenant_id).get(_caller(ctx), connection_id)),
        convert_case=False,
    )


@app.delete("/agents/connections/<connection_id>")
@tracer.capture_method
def disconnect(connection_id: str):
    ctx = get_current_context()
    _service(ctx.tenant_id).disconnect(_caller(ctx), connection_id)
    return json_response(None, status_code=204)


@app.post("/agents/connections/<connection_id>/reconnect")
@tracer.capture_method
def reconnect(connection_id: str):
    ctx = get_current_context()

    def produce():
        return _service(ctx.tenant_id).reconnect(_caller(ctx), connection_id).to_api(), 201

    answer, status = _idempotent(
        ctx, f"POST /agents/connections/{connection_id}/reconnect", {}, produce
    )
    return json_response(answer, status_code=status, convert_case=False)


@app.get("/agents/oauth/attempts/<attempt_id>")
@tracer.capture_method
def read_attempt(attempt_id: str):
    ctx = get_current_context()
    return json_response(
        _service(ctx.tenant_id).read(_caller(ctx), attempt_id).to_api(), convert_case=False
    )


@app.post("/agents/oauth/complete")
@tracer.capture_method
def complete():
    ctx = get_current_context()
    body = _body()
    session_reference = str(body.get("sessionReference") or "")
    if not session_reference:
        raise FabricError(
            SharedErrorCode.VALIDATION_ERROR,
            "sessionReference is required",
            details={"field": "sessionReference"},
        )
    # The state never reaches the idempotency hash: its nonce is a secret.
    hashed = {"sessionReference": session_reference}

    def produce():
        from routes.mcp_servers import complete_target_sign_in

        if not body.get("state"):
            # A user-delegated server's first sign-in has no state (fallback).
            target = complete_target_sign_in(ctx, session_reference)
            if target is not None:
                return target, 200
        conn = _service(ctx.tenant_id).complete(
            _caller(ctx), state=body.get("state") or None, session_reference=session_reference
        )
        return connection_view(conn), 200

    answer, status = _idempotent(ctx, "POST /agents/oauth/complete", hashed, produce)
    return json_response(answer, status_code=status, convert_case=False)


def on_scope_decision(tenant_id: str, action: Any, *, approved: bool) -> None:
    """Called by the action decision route for an oauth-scope action."""
    _service(tenant_id).on_scope_decision(action.action_id, approved=approved)
