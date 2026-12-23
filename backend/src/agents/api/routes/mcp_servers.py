"""MCP server and tool routes.

``POST /agents/mcp-servers`` registers a server and answers 202 ``validating``.
Within the request ToolRegistry writes the API key or client secret into the
server's credential secret, creates the credential provider that reads it,
drops the value, and creates the gateway target. The health
worker then waits for the target to be READY, lists its tools through the
gateway and finishes the validation (steps 2 and 4); the route asks it to start
at once with an asynchronous invoke. The secret value never reaches the
idempotency hash, a log, a stored row or an answer.

Each state change writes its event in the same transaction. The
edge permissions are in ``route_permissions.py``; the handler applies the owner
checks of the domain service.
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger
from domain.errors import FabricError, NotFoundError, SharedErrorCode
from domain.models import McpServer, OutboxRecord, ServerStatus, ToolDefinition
from domain.tools_registry import (
    ToolCaller,
    ToolRegistryService,
    request_hash_body,
)
from handler import app, tracer

from routes.registry import (
    TABLE_NAME,
    _event,
    _event_tenant,
    _idempotent,
    _now,
    _owner_switches,
    _permissions,
    _team_admin,
)
from shared_utilities import get_current_context, json_response, paginated_response

logger = Logger(child=True)

# ------------------------------------------------------------------ wiring


def _body() -> dict[str, Any]:
    """The JSON body as sent: ToolRegistryService reads the API's camelCase names."""
    raw = app.current_event.json_body
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise FabricError(
            SharedErrorCode.VALIDATION_ERROR, "the request body must be a JSON object"
        )
    return raw


def _caller(ctx: Any) -> ToolCaller:
    return ToolCaller(
        user_id=str(getattr(ctx, "user_id", "") or ""),
        permissions=_permissions(ctx),
        team_ids=[str(t) for t in (getattr(ctx, "teams", None) or [])],
    )


def _tools(ctx: Any) -> tuple[Any, ToolRegistryService]:
    from infra import toolregistry_service

    return toolregistry_service.build(
        ctx.tenant_id,
        TABLE_NAME,
        owner_kind_allowed=_owner_switches(ctx.tenant_id),
        team_admin=_team_admin(ctx.tenant_id),
        clock=_now,
    )


def _aws(tenant_id: str) -> Any:
    from infra.toolregistry_agentcore import ToolRegistryAgentCore

    return ToolRegistryAgentCore(tenant_id=tenant_id)


def _start_validation(
    server_id: str, tenant_id: str, *, mode: str = "validate", actor: str = ""
) -> None:
    """Ask the health worker to look at this server now; the schedule backs it up."""
    fn = os.environ.get("AGENTS_SERVER_HEALTH_FUNCTION", "")
    if not fn:
        return
    import boto3

    try:
        boto3.client("lambda").invoke(
            FunctionName=fn,
            InvocationType="Event",
            Payload=json.dumps(
                {"serverId": server_id, "tenantId": tenant_id, "mode": mode, "actor": actor}
            ).encode(),
        )
    except Exception as exc:  # noqa: BLE001 — the 5-minute cycle picks it up
        logger.warning("validation start not sent", extra={"error": type(exc).__name__})


# ------------------------------------------------------------------ views


def _server_view(server: McpServer, profile: Any) -> dict[str, Any]:
    view: dict[str, Any] = {
        "id": server.server_id,
        "ownerScope": server.owner_scope.value,
        "teamId": server.team_id,
        "displayName": server.display_name,
        "endpoint": server.endpoint,
        "transport": server.transport,
        "credentialProfile": _profile_view(profile),
        "approvalStatus": server.approval_status.value,
        "riskTier": server.risk_tier.value,
        "status": server.status.value,
        "health": server.health.value,
        "validationReport": server.validation_report or {},
    }
    return view


def _profile_view(profile: Any) -> dict[str, Any] | None:
    """Write-only secrets are never read back."""
    if profile is None:
        return None
    kind = profile.kind.value
    view: dict[str, Any] = {"kind": kind}
    if kind == "api-key":
        view.update(
            apiKeyHeaderName=profile.api_key_header_name,
            apiKeyPrefix=profile.api_key_prefix,
            apiKeySetAt=profile.api_key_set_at,
        )
    elif kind in ("m2m", "user-delegated"):
        view.update(
            provider=profile.provider,
            scopes=list(profile.scopes),
            clientId=profile.client_id,
            clientSecretSetAt=profile.client_secret_set_at,
        )
        for key, value in (
            ("discoveryUrl", profile.discovery_url),
            ("issuer", profile.issuer),
            ("authorizationEndpoint", profile.authorization_endpoint),
            ("tokenEndpoint", profile.token_endpoint),
        ):
            if value:
                view[key] = value
        if kind == "user-delegated":
            view["callbackUrl"] = profile.callback_url
    return {k: v for k, v in view.items() if v is not None or k == "callbackUrl"}


def _tool_view(tool: ToolDefinition) -> dict[str, Any]:
    return {
        "id": tool.tool_id,
        "serverId": tool.server_id,
        "name": tool.alias or tool.source_name,
        "description": tool.description or "",
        "effectClass": tool.effect_class.value,
        "approvalNeed": tool.approval_need.value,
        "recordedEffectClass": tool.recorded_effect_class.value,
        "recordedApprovalNeed": tool.recorded_approval_need.value,
        "status": tool.status.value,
        "version": str(tool.version),
    }


def _view(repo: Any, server: McpServer) -> dict[str, Any]:
    return _server_view(server, repo.get_profile(server.credential_profile_id or ""))


def _require_server(repo: Any, server_id: str) -> McpServer:
    server = repo.get_server(server_id)
    if server is None:
        raise NotFoundError("MCP server not found")
    return server


def _visible(server: McpServer, ctx: Any) -> bool:
    """Lists narrow to what the caller may see."""
    scope = server.owner_scope.value
    if scope in ("platform", "tenant"):
        return True
    if scope == "team":
        teams = {str(t) for t in (getattr(ctx, "teams", None) or [])}
        return server.team_id in teams or "agents:manage" in _permissions(ctx)
    return server.owner_id == ctx.user_id or "agents:manage" in _permissions(ctx)


def _server_event(ctx: Any, detail_type: str, server: McpServer, **fields: Any) -> OutboxRecord:
    return _event(
        ctx,
        detail_type,
        tenant_id=_event_tenant(server.owner_scope, ctx.tenant_id),
        server_id=server.server_id,
        **fields,
    )


# ------------------------------------------------------------------ servers


@app.get("/agents/mcp-servers")
@tracer.capture_method
def list_mcp_servers():
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    repo, _ = _tools(ctx)
    servers = [s for s in repo.list_servers() if _visible(s, ctx)]
    for key, attr in (("ownerScope", "owner_scope"), ("approvalStatus", "approval_status")):
        if params.get(key):
            servers = [s for s in servers if getattr(s, attr).value == params[key]]
    if params.get("teamId"):
        servers = [s for s in servers if s.team_id == params["teamId"]]
    servers.sort(key=lambda s: (s.display_name.lower(), s.server_id))
    return paginated_response([_view(repo, s) for s in servers], convert_case=False)


@app.post("/agents/mcp-servers")
@tracer.capture_method
def register_mcp_server():
    ctx = get_current_context()
    body = _body()

    def produce():
        repo, service = _tools(ctx)

        def registered(item: dict[str, Any]) -> list[OutboxRecord]:
            # The server row is the first write (ToolRegistryService.register).
            server = McpServer.model_validate(item)
            return [
                _server_event(
                    ctx,
                    "McpServerRegistered",
                    server,
                    owner_scope=server.owner_scope.value,
                    approval_status=server.approval_status.value,
                )
            ]

        with repo.emitting(registered):
            result = service.register(tenant_id=ctx.tenant_id, body=body, caller=_caller(ctx))
        server = _create_gateway_resources(ctx, repo, service, result)
        _start_validation(server.server_id, ctx.tenant_id)
        return _view(repo, server), 202

    # The key and the client secret never reach the idempotency hash.
    answer, status = _idempotent(ctx, "POST /agents/mcp-servers", request_hash_body(body), produce)
    return json_response(answer, status_code=status, convert_case=False)


def _create_gateway_resources(ctx: Any, repo: Any, service: Any, result: Any) -> McpServer:
    """Secret, provider, then target; a failure fails validation."""
    from botocore.exceptions import BotoCoreError, ClientError

    aws = _aws(ctx.tenant_id)
    server, profile = result.server, result.profile
    try:
        provider_arn = None
        if profile is not None:
            secret_arn = aws.write_secret(profile, result.secret or "", server_id=server.server_id)
            provider = aws.create_provider(
                profile, secret_arn=secret_arn, server_id=server.server_id
            )
            provider_arn = provider["arn"]
            profile = profile.model_copy(update={"credential_secret_arn": secret_arn})
            repo.put_profile(profile)
            if provider.get("callbackUrl"):
                profile = service.set_callback_url(server.server_id, provider["callbackUrl"])
        target_id = aws.create_target(server, profile, provider_arn=provider_arn, wait=False)
    except (ClientError, BotoCoreError) as exc:
        # A service refusal or a client-side SDK error (an old botocore): the
        # validation fails with the reason, never a 502.
        code = (
            exc.response.get("Error", {}).get("Code", "")
            if isinstance(exc, ClientError)
            else type(exc).__name__
        )
        logger.warning(
            "gateway resources failed",
            extra={
                "server_id": server.server_id,
                "code": code,
                "operation": getattr(exc, "operation_name", None),
            },
        )
        return service.complete_validation(server.server_id, {"error": f"gateway-{code}"})
    finally:
        result.secret = None  # dropped
    server = server.model_copy(update={"gateway_target_id": target_id})
    repo.put_server(server)
    return server


@app.get("/agents/mcp-servers/<server_id>")
@tracer.capture_method
def get_mcp_server(server_id: str):
    ctx = get_current_context()
    repo, _ = _tools(ctx)
    server = _require_server(repo, server_id)
    if not _visible(server, ctx):
        raise NotFoundError("MCP server not found")
    return json_response(_view(repo, server), convert_case=False)


@app.get("/agents/mcp-servers/<server_id>/activity")
@tracer.capture_method
def server_activity(server_id: str):
    """The server's registry changes and
    recent tool calls, newest first and cursor-paged, for whoever may manage it.

    A tool-call entry names the tool, the outcome and when, never who called it.
    Anyone else gets 404, as for an unknown server.
    """
    from infra.fabric_repositories import ServerActivityRepository

    from shared_utilities.pagination import parse_page_size

    ctx = get_current_context()
    repo, service = _tools(ctx)
    server = _require_server(repo, server_id)
    if not service.may_read_activity(server, _caller(ctx)):
        raise NotFoundError("MCP server not found")
    params = app.current_event.query_string_parameters or {}
    page_size = parse_page_size(params, "pageSize", default=50, maximum=100)
    rows, next_cursor = ServerActivityRepository(TABLE_NAME).list(
        ctx.tenant_id, server_id, limit=page_size, cursor=params.get("cursor") or None
    )
    items = [
        {
            "kind": row.get("kind"),
            "occurredAt": row.get("occurred_at"),
            "performedBy": row.get("performed_by"),
            "change": row.get("change"),
            "toolId": row.get("tool_id"),
            "outcome": row.get("outcome"),
        }
        for row in rows
    ]
    return paginated_response(
        items,
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        page_size=page_size,
        convert_case=False,
    )


@app.patch("/agents/mcp-servers/<server_id>")
@tracer.capture_method
def change_mcp_server(server_id: str):
    """A rename, or a credential rotation by PutSecretValue only (path G)."""
    ctx = get_current_context()
    body = _body()
    repo, service = _tools(ctx)
    server = _require_server(repo, server_id)
    service.require_edit(server, _caller(ctx))
    if "displayName" in body:
        name = str(body.get("displayName") or "").strip()
        if not name or len(name) > 120:
            from domain.tools_registry import ToolValidationError

            raise ToolValidationError(
                "displayName must be 1 to 120 characters", field="displayName"
            )
        server = server.model_copy(update={"display_name": name})
        repo.put_server(server)
    patch = body.get("credentialProfile") or {}
    rotated = patch.get("apiKey") or patch.get("clientSecret")
    if patch:
        profile = repo.get_profile(server.credential_profile_id or "")
        if profile is None:
            from domain.tools_registry import ToolValidationError

            raise ToolValidationError("the server has no credential", field="credentialProfile")
        now = _now()
        update: dict[str, Any] = {}
        if "scopes" in patch:
            update["scopes"] = [str(s) for s in patch.get("scopes") or []]
        if profile.kind.value == "api-key":
            for key, attr in (
                ("apiKeyHeaderName", "api_key_header_name"),
                ("apiKeyPrefix", "api_key_prefix"),
            ):
                if key in patch:
                    update[attr] = patch[key]
            if patch.get("apiKey"):
                update["api_key_set_at"] = now
        elif patch.get("clientSecret"):
            update["client_secret_set_at"] = now
        if rotated:
            _aws(ctx.tenant_id).rotate_secret(profile, str(rotated))
        repo.put_profile(profile.model_copy(update=update))
        if rotated:
            _start_validation(server_id, ctx.tenant_id, mode="resync", actor=ctx.user_id)
    return json_response(_view(repo, server), convert_case=False)


@app.delete("/agents/mcp-servers/<server_id>")
@tracer.capture_method
def retire_mcp_server(server_id: str):
    ctx = get_current_context()
    repo, service = _tools(ctx)
    server = _require_server(repo, server_id)
    profile = repo.get_profile(server.credential_profile_id or "")
    from routes.registry import _assignment_removals

    # Its assignments go in the same write as the server row.
    deletes, audits = _assignment_removals(ctx, "server", server_id)
    with (
        repo.emitting([_server_event(ctx, "McpServerRetired", server)]),
        repo.with_extra(audits, deletes),
    ):
        server, teardown = service.retire(server_id, caller=_caller(ctx))
    if teardown:
        steps = [(kind, _physical_id(kind, value, server)) for kind, value in teardown]
        try:
            _aws(ctx.tenant_id).teardown(
                steps, provider_kind=profile.kind.value if profile else None
            )
        except Exception as exc:  # noqa: BLE001 — the server is retired; the sweeper has the rest
            # What was not deleted stays registered, so the runtime-resource
            # sweeper removes it.
            logger.warning(
                "server teardown incomplete",
                extra={"server_id": server_id, "error": type(exc).__name__},
            )
            # The health cycle retries it (a target waiting for its first
            # sign-in cannot be deleted until AgentCore fails it).
            service.mark_teardown_pending(server_id, pending=True)
    return json_response(None, status_code=204)


def _physical_id(kind: str, value: str, server: McpServer) -> str:
    """The target is deleted by id once it has one; the others by name."""
    if kind == "gateway_target" and server.gateway_target_id:
        return server.gateway_target_id
    return value


@app.post("/agents/mcp-servers/<server_id>/authorize")
@tracer.capture_method
def authorize_mcp_server(server_id: str):
    """A user-delegated server's first sign-in (domain/target_auth.py).

    Whoever may edit the server gets the gateway target's sign-in link while
    the target waits for it; the landing route completes it. The link is
    returned only to the caller and never logged."""
    from infra.oauth_ports import target_auth_service

    ctx = get_current_context()
    repo, service = _tools(ctx)
    server = _require_server(repo, server_id)
    service.require_edit(server, _caller(ctx))
    profile = repo.get_profile(server.credential_profile_id or "")
    if profile is None or profile.kind.value != "user-delegated" or not server.gateway_target_id:
        raise FabricError(
            SharedErrorCode.CONFLICT, "this server needs no first sign-in", http_status=409
        )
    status, authorization = _aws(ctx.tenant_id).target_authorization(server.gateway_target_id)
    started = target_auth_service(ctx.tenant_id, TABLE_NAME).start(
        tenant_id=ctx.tenant_id,
        server_id=server_id,
        user_id=ctx.user_id,
        status=status,
        authorization=authorization,
    )
    view = {
        "status": started["status"],
        "authorizationUrl": started.get("authorizationUrl"),
        "expiresAt": started.get("expiresAt"),
    }
    payload = {k: v for k, v in view.items() if v is not None}
    return json_response(payload, convert_case=False)


def complete_target_sign_in(ctx: Any, session_reference: str) -> dict[str, Any] | None:
    """The landing route's hook: a target first sign-in, else None. On success
    the server is checked again and the answer is Connection-shaped."""
    from infra.oauth_ports import target_auth_service

    server_id = target_auth_service(ctx.tenant_id, TABLE_NAME).complete(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, session_reference=session_reference
    )
    if server_id is None:
        return None
    repo, _ = _tools(ctx)
    server = repo.get_server(server_id)
    profile = repo.get_profile(server.credential_profile_id or "") if server else None
    if server is not None and server.status.value != "retired":
        repo.put_server(
            server.model_copy(
                update={
                    "status": ServerStatus.VALIDATING,
                    "validating_since": _now(),
                    "first_sign_in_at": _now(),
                }
            )
        )
        _start_validation(server_id, ctx.tenant_id, mode="validate", actor=ctx.user_id)
    return {
        "id": server_id,
        "ownerScope": "tenant",
        "serverId": server_id,
        "provider": (profile.provider if profile else None)
        or (server.display_name if server else ""),
        "grantedScopes": list(profile.scopes or []) if profile else [],
        "status": "authorized",
        "lastAuthorizedAt": _now(),
        "accountLabel": None,
    }


@app.post("/agents/mcp-servers/<server_id>/approve")
@tracer.capture_method
def approve_mcp_server(server_id: str):
    ctx = get_current_context()
    body = _body()
    decision = body.get("decision")
    if decision not in ("approve", "reject"):
        from domain.tools_registry import ToolValidationError

        raise ToolValidationError("decision is approve or reject", field="decision")

    def produce():
        repo, service = _tools(ctx)
        server = _require_server(repo, server_id)
        event = _server_event(
            ctx,
            "McpServerApproved",
            server,
            decision="approved" if decision == "approve" else "rejected",
        )
        with repo.emitting([event]):
            decided = service.decide(server_id, approve=decision == "approve", caller=_caller(ctx))
        return _view(repo, decided), 200

    answer, status = _idempotent(
        ctx, f"POST /agents/mcp-servers/{server_id}/approve", body, produce
    )
    return json_response(answer, status_code=status, convert_case=False)


@app.post("/agents/mcp-servers/<server_id>/suspend")
@tracer.capture_method
def suspend_mcp_server(server_id: str):
    ctx = get_current_context()
    body = _body()
    reason = str(body.get("reason") or "").strip()
    if not reason:
        from domain.tools_registry import ToolValidationError

        raise ToolValidationError("reason is required", field="reason")

    def produce():
        repo, service = _tools(ctx)
        server = _require_server(repo, server_id)
        with repo.emitting([_server_event(ctx, "McpServerSuspended", server, reason=reason[:500])]):
            suspended = service.suspend(server_id, caller=_caller(ctx), reason=reason[:500])
        return _view(repo, suspended), 200

    answer, status = _idempotent(
        ctx, f"POST /agents/mcp-servers/{server_id}/suspend", body, produce
    )
    return json_response(answer, status_code=status, convert_case=False)


@app.post("/agents/mcp-servers/<server_id>/resume")
@tracer.capture_method
def resume_mcp_server(server_id: str):
    ctx = get_current_context()

    def produce():
        repo, service = _tools(ctx)
        resumed = service.resume(server_id, caller=_caller(ctx))
        return _view(repo, resumed), 200

    answer, status = _idempotent(ctx, f"POST /agents/mcp-servers/{server_id}/resume", {}, produce)
    return json_response(answer, status_code=status, convert_case=False)


@app.post("/agents/mcp-servers/<server_id>/sync")
@tracer.capture_method
def sync_mcp_server(server_id: str):
    """Path A: re-sync through the target; the worker re-scans (202)."""
    ctx = get_current_context()

    def produce():
        repo, service = _tools(ctx)
        server = _require_server(repo, server_id)
        service._require_manage(server, _caller(ctx))  # noqa: SLF001
        if server.status.value in ("retired", "validating"):
            raise FabricError(
                SharedErrorCode.CONFLICT,
                f"a {server.status.value} server cannot re-sync",
                http_status=409,
            )
        if server.gateway_target_id:
            aws = _aws(ctx.tenant_id)
            try:
                aws.synchronize(server.gateway_target_id)
            except Exception as exc:  # noqa: BLE001 — the worker's scan reports the failure
                logger.warning("synchronize failed", extra={"error": type(exc).__name__})
        _start_validation(server_id, ctx.tenant_id, mode="resync", actor=ctx.user_id)
        return _view(repo, server), 202

    answer, status = _idempotent(ctx, f"POST /agents/mcp-servers/{server_id}/sync", {}, produce)
    return json_response(answer, status_code=status, convert_case=False)


# ------------------------------------------------------------------ tools


def _require_tool(repo: Any, tool_id: str) -> ToolDefinition:
    tool = repo.get_tool(tool_id)
    if tool is None:
        raise NotFoundError("tool not found")
    return tool


@app.get("/agents/tools/<tool_id>")
@tracer.capture_method
def get_tool(tool_id: str):
    ctx = get_current_context()
    repo, _ = _tools(ctx)
    tool = _require_tool(repo, tool_id)
    server = repo.get_server(tool.server_id)
    if server is None or not _visible(server, ctx):
        raise NotFoundError("tool not found")
    return json_response(_tool_view(tool), convert_case=False)


@app.patch("/agents/tools/<tool_id>")
@tracer.capture_method
def change_tool(tool_id: str):
    """Stricter only; a looser one is 422."""
    ctx = get_current_context()
    body = _body()
    repo, service = _tools(ctx)
    _require_tool(repo, tool_id)
    tool = service.change_tool(
        tool_id,
        caller=_caller(ctx),
        effect_class=body.get("effectClass"),
        approval_need=body.get("approvalNeed"),
    )
    return json_response(_tool_view(tool), convert_case=False)


@app.post("/agents/tools/<tool_id>/approve")
@tracer.capture_method
def release_tool(tool_id: str):
    ctx = get_current_context()

    def produce():
        repo, service = _tools(ctx)
        _require_tool(repo, tool_id)
        return _tool_view(service.release_tool(tool_id, caller=_caller(ctx))), 200

    answer, status = _idempotent(ctx, f"POST /agents/tools/{tool_id}/approve", {}, produce)
    return json_response(answer, status_code=status, convert_case=False)
